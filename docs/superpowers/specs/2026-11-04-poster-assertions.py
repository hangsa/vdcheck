"""「下载海报」的行为断言。

对照 2026-11-04 的需求: 主窗口「定点截图」右边加一个「下载海报」按钮,
弹窗里能选文档 (csv/xlsx) → 分析 (看前 5 条 + 选海报链接字段) → 下载。

跑法:
    QT_QPA_PLATFORM=offscreen python docs/superpowers/specs/2026-11-04-poster-assertions.py
退出码 0 = 全部通过；非 0 = 有失败。
"""
import os
import shutil
import sys
import tempfile
import time
import zipfile

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(_HERE)))
sys.path.insert(0, _ROOT)

_tmpdirs: list[str] = []


def mkdtemp(prefix: str = 'vdcheck_poster_') -> str:
    path = tempfile.mkdtemp(prefix=prefix)
    _tmpdirs.append(path)
    return path


def cleanup_tmpdirs() -> None:
    for path in _tmpdirs:
        shutil.rmtree(path, ignore_errors=True)
    _tmpdirs.clear()


os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication, QDialog, QMessageBox  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)

import video_core  # noqa: E402
import video_qt  # noqa: E402

_failures: list[str] = []
msgbox_log: list[tuple[str, str, str]] = []


def stub_msgbox(kind: str):
    def _stub(parent, title, text, *args, **kwargs):
        msgbox_log.append((kind, title, text))
        return QMessageBox.Ok
    return _stub


def check(name: str, condition: bool, detail: str = "") -> None:
    mark = "✓" if condition else "✗"
    line = f"  {mark} {name}" + (f" — {detail}" if detail else "")
    print(line)
    if not condition:
        _failures.append(line)


def section(title: str) -> None:
    print(f"\n=== {title} ===")


# ---------------------------------------------------------------- 文档样本

# 一张**真实形状**的表: 剧名整个片子一样 (→ 文件夹名), 集名逐行不同
# (→ 每个海报的文件名), 海报链接是链接, 时长是数字 (不该被当文件名来源)
CSV_HEADERS = ['剧名', '集名', '海报链接', '时长']
CSV_ROWS = [
    ['星穹计划', '第01集', 'http://x.test/a.jpg', '90'],
    ['天启纪元', '第02集', 'http://x.test/b.jpg', '95'],
    ['星穹计划', '第03集', 'http://x.test/c.jpg', '100'],
    ['苍山洱海', '第04集', 'http://x.test/d.jpg', '88'],
    ['北纬三十度', '第05集', 'http://x.test/e.jpg', '77'],
    ['南风知我意', '第06集', 'http://x.test/f.jpg', '66'],
    ['长夜行', '第07集', 'http://x.test/g.jpg', '55'],
    ['春日迟迟', '第08集', 'http://x.test/h.jpg', '44'],
]


def write_csv(path: str, encoding: str = 'utf-8-sig', bom: bool = True) -> str:
    lines = [','.join(CSV_HEADERS)]
    for row in CSV_ROWS:
        lines.append(','.join(row))
    data = '\n'.join(lines) + '\n'
    with open(path, 'w', encoding=encoding, newline='') as f:
        f.write(data)
    return path


def _col_letter(idx: int) -> str:
    """0 → 'A', 25 → 'Z', 26 → 'AA'。"""
    s = ''
    idx += 1
    while idx:
        idx, rem = divmod(idx - 1, 26)
        s = chr(65 + rem) + s
    return s


def _xml_escape(text: str) -> str:
    return (text.replace('&', '&amp;').replace('<', '&lt;')
            .replace('>', '&gt;').replace('"', '&quot;'))


def make_xlsx(path: str, headers: list[str], rows: list[list[str]],
              use_shared: bool = True) -> str:
    """造一个最小可读的 xlsx (自己写 zip + XML, 不引第三方库)。

    use_shared=True  → 字符串走 sharedStrings.xml (Excel/WPS 的常见做法)
    use_shared=False → 字符串走 inlineStr (t="inlineStr")
    """
    ns = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
    rel_ns = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'

    all_cells = [headers] + rows
    shared: list[str] = []
    index: dict[str, int] = {}

    def sid(text: str) -> int:
        if text not in index:
            index[text] = len(shared)
            shared.append(text)
        return index[text]

    sheet_rows = []
    for r, cells in enumerate(all_cells, start=1):
        parts = []
        for c, value in enumerate(cells):
            ref = f'{_col_letter(c)}{r}'
            if use_shared:
                parts.append(f'<c r="{ref}" t="s"><v>{sid(value)}</v></c>')
            else:
                parts.append(
                    f'<c r="{ref}" t="inlineStr"><is><t>{_xml_escape(value)}</t></is></c>')
        sheet_rows.append(f'<row r="{r}">' + ''.join(parts) + '</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<worksheet xmlns="{ns}"><sheetData>'
        + ''.join(sheet_rows) + '</sheetData></worksheet>')

    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<workbook xmlns="{ns}" xmlns:r="{rel_ns}">'
        '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets>'
        '</workbook>')

    rels = [
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/'
        'officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/>',
    ]
    if use_shared:
        rels.append(
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/'
            'officeDocument/2006/relationships/sharedStrings" '
            'Target="sharedStrings.xml"/>')
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/'
        '2006/relationships">' + ''.join(rels) + '</Relationships>')

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/'
        'content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-'
        'package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.'
        'openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/'
        'vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        + ('<Override PartName="/xl/sharedStrings.xml" ContentType="application/'
           'vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
           if use_shared else '')
        + '</Types>')

    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
        'relationships"><Relationship Id="rId1" Type="http://schemas.'
        'openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>')

    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', content_types)
        z.writestr('_rels/.rels', root_rels)
        z.writestr('xl/workbook.xml', workbook_xml)
        z.writestr('xl/_rels/workbook.xml.rels', rels_xml)
        z.writestr('xl/worksheets/sheet1.xml', sheet_xml)
        if use_shared:
            items = ''.join(f'<si><t>{_xml_escape(s)}</t></si>' for s in shared)
            z.writestr('xl/sharedStrings.xml',
                       '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                       f'<sst xmlns="{ns}" count="{len(shared)}" '
                       f'uniqueCount="{len(shared)}">{items}</sst>')
    return path


def make_jpeg(path: str, payload: bytes = b'\xff\xd8\xff\xe0' + b'x' * 200) -> str:
    with open(path, 'wb') as f:
        f.write(payload)
    return path


# ---------------------------------------------------------------- 纯逻辑

def test_read_csv():
    section('读 csv')
    d = mkdtemp()
    path = write_csv(os.path.join(d, '清单.csv'))
    doc = video_core.read_tabular_document(path)
    check('表头读对', doc.headers == CSV_HEADERS, f"got={doc.headers!r}")
    check('行数读对', len(doc.rows) == 8, f"got={len(doc.rows)}")
    check('第一行数据读对', doc.rows[0] == CSV_ROWS[0], f"got={doc.rows[0]!r}")
    check('utf-8 BOM 被吃掉', not doc.headers[0].startswith('\ufeff'),
          f"got={doc.headers[0]!r}")

    path_gbk = os.path.join(d, 'gbk.csv')
    with open(path_gbk, 'w', encoding='gbk', newline='') as f:
        f.write('partname,海报链接\n星穹计划,http://x.test/a.jpg\n')
    doc2 = video_core.read_tabular_document(path_gbk)
    check('GBK 编码读对', doc2.rows[0][0] == '星穹计划',
          f"got={doc2.rows[0][0]!r}")

    doc3 = video_core.read_tabular_document(path, has_header=False)
    check('无表头模式: 列名兜底', doc3.headers[0].startswith('字段'),
          f"got={doc3.headers[0]!r}")
    check('无表头模式: 第一行也当数据', len(doc3.rows) == 9,
          f"got={len(doc3.rows)}")


def test_read_xlsx():
    section('读 xlsx')
    d = mkdtemp()
    shared_path = make_xlsx(os.path.join(d, 'shared.xlsx'),
                             CSV_HEADERS, CSV_ROWS, use_shared=True)
    doc = video_core.read_tabular_document(shared_path)
    check('sharedStrings: 表头读对', doc.headers == CSV_HEADERS,
          f"got={doc.headers!r}")
    check('sharedStrings: 行数读对', len(doc.rows) == 8, f"got={len(doc.rows)}")
    check('sharedStrings: 数据读对', doc.rows[1] == CSV_ROWS[1],
          f"got={doc.rows[1]!r}")

    inline_path = make_xlsx(os.path.join(d, 'inline.xlsx'), CSV_HEADERS,
                             CSV_ROWS, use_shared=False)
    doc2 = video_core.read_tabular_document(inline_path)
    check('inlineStr: 表头读对', doc2.headers == CSV_HEADERS,
          f"got={doc2.headers!r}")
    check('inlineStr: 数据读对', doc2.rows[0] == CSV_ROWS[0],
          f"got={doc2.rows[0]!r}")

    # 数字单元格: 整数别写成 '90.0'
    num_path = make_xlsx(os.path.join(d, 'num.xlsx'), ['partname', '时长'],
                         [['甲', '90'], ['乙', '95.5']])
    doc3 = video_core.read_tabular_document(num_path)
    check('数字单元格: 整数不带小数点', doc3.rows[0][1] == '90',
          f"got={doc3.rows[0][1]!r}")
    check('数字单元格: 小数保留', doc3.rows[1][1] == '95.5',
          f"got={doc3.rows[1][1]!r}")


def test_bad_format():
    section('不支持的格式')
    d = mkdtemp()
    xls = os.path.join(d, '老表.xls')
    with open(xls, 'wb') as f:
        f.write(b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1')
    try:
        video_core.read_tabular_document(xls)
        check('.xls 应当报错', False, '没抛异常')
    except video_core.DocumentFormatError as exc:
        check('.xls 报错并提示另存为', '另存为' in str(exc) and '.xlsx' in str(exc),
              f"got={str(exc)!r}")

    other = os.path.join(d, '文档.docx')
    with open(other, 'wb') as f:
        f.write(b'not a table')
    try:
        video_core.read_tabular_document(other)
        check('.docx 应当报错', False, '没抛异常')
    except video_core.DocumentFormatError:
        check('.docx 报错', True)

    missing = os.path.join(d, '不存在.csv')
    try:
        video_core.read_tabular_document(missing)
        check('文件不存在应当报错', False, '没抛异常')
    except (video_core.DocumentFormatError, FileNotFoundError, OSError):
        check('文件不存在报错', True)


def test_guess_columns():
    section('自动猜字段')
    headers = CSV_HEADERS
    rows = CSV_ROWS
    check('海报链接字段: 按列名猜',
          video_core.guess_link_columns(headers, rows) == [2],
          f"got={video_core.guess_link_columns(headers, rows)}")
    check('文件名来源: 按列名猜 (集名)',
          video_core.guess_partname_column(headers, rows) == 1,
          f"got={video_core.guess_partname_column(headers, rows)}")
    check('命名来源: 按列名猜 (剧名)',
          video_core.guess_clipname_column(headers, rows) == 0,
          f"got={video_core.guess_clipname_column(headers, rows)}")

    # 列名里没有线索 → 看值是不是像链接
    h2 = ['甲', '乙']
    r2 = [['x', 'http://x.test/1.jpg']]
    check('海报链接字段: 按值猜',
          video_core.guess_link_columns(h2, r2) == [1],
          f"got={video_core.guess_link_columns(h2, r2)}")

    # 全无线索 → 一列都不认 (让用户自己勾, 不偷偷拿错的列去下载)
    h3 = ['甲', '乙']
    r3 = [['x', 'y']]
    check('海报链接字段: 无线索 → 一个都不认',
          video_core.guess_link_columns(h3, r3) == [],
          f"got={video_core.guess_link_columns(h3, r3)}")
    check('命名来源字段: 无线索退回第一列',
          video_core.guess_partname_column(h3, r3) == 0)

    # 中文列名
    h4 = ['剧名', '海报']
    r4 = [['甲', 'http://x.test/1.jpg']]
    check('海报链接字段: 中文列名「海报」',
          video_core.guess_link_columns(h4, r4) == [1],
          f"got={video_core.guess_link_columns(h4, r4)}")
    check('命名来源字段: 中文列名「剧名」',
          video_core.guess_partname_column(h4, r4) == 0,
          f"got={video_core.guess_partname_column(h4, r4)}")

    # **多个链接字段** (2026-11-04 用户要求)
    h5 = ['partname', '竖版海报', '横版海报', '时长']
    r5 = [['甲', 'http://x.test/v.jpg', 'http://x.test/h.jpg', '90']]
    check('海报链接字段: 多个都认出来',
          video_core.guess_link_columns(h5, r5) == [1, 2],
          f"got={video_core.guess_link_columns(h5, r5)}")
    h6 = ['甲', '乙', '丙']
    r6 = [['x', 'http://x.test/1.jpg', 'http://x.test/2.jpg']]
    check('海报链接字段: 按值认出多列',
          video_core.guess_link_columns(h6, r6) == [1, 2],
          f"got={video_core.guess_link_columns(h6, r6)}")
    # 列名像但值不是链接 → 不认 (免得把「图片说明」当下图链接)
    h7 = ['海报', '备注']
    r7 = [['这是一段说明', 'x']]
    check('海报链接字段: 列名像但值不是链接 → 不认',
          video_core.guess_link_columns(h7, r7) == [],
          f"got={video_core.guess_link_columns(h7, r7)}")


def test_multi_link_jobs():
    section('多个链接字段 → 多个任务')
    rows = [['甲', 'http://x/v.jpg', 'http://x/h.jpg'],
            ['乙', 'http://x/v2.jpg', '']]
    jobs = video_core.build_poster_jobs(
        rows, 0, [(1, '竖版海报'), (2, '横版海报')], '{partname}-{imgcol}')
    check('每个 (行, 链接字段) 一个任务', len(jobs) == 3, f"got={len(jobs)}")
    check('文件名里的 imgcol 取**列名**',
          jobs[0] == ('http://x/v.jpg', '甲-竖版海报')
          and jobs[1] == ('http://x/h.jpg', '甲-横版海报'),
          f"got={jobs[:2]!r}")
    check('空链接的格子跳过',
          jobs[2] == ('http://x/v2.jpg', '乙-竖版海报'), f"got={jobs[2]!r}")


def test_render_filename():
    section('命名规则渲染')
    name = video_core.render_filename('{partname}-{imgcol}', '星穹计划', '海报链接')
    check('花括号模板', name == '星穹计划-海报链接', f"got={name!r}")
    name2 = video_core.render_filename('[partname]-[imgcol]', '星穹计划', '海报链接')
    check('方括号模板 (用户原文的写法)', name2 == '星穹计划-海报链接',
          f"got={name2!r}")
    name3 = video_core.render_filename('{partname}', '星穹计划', '海报链接')
    check('只有 partname', name3 == '星穹计划', f"got={name3!r}")

    bad = video_core.render_filename('{partname}:{imgcol}', 'a/b:c', 'x')
    check('非法字符换成 _', ':' not in bad and '/' not in bad, f"got={bad!r}")

    empty = video_core.render_filename('{partname}', '', '海报链接')
    check('空名字不返回空串', bool(empty), f"got={empty!r}")


def test_extension():
    section('扩展名推断')
    check('URL 带后缀',
          video_core.extension_for_url('http://x.test/a.jpg') == '.jpg')
    check('URL 带 png',
          video_core.extension_for_url('http://x.test/a.PNG') == '.png')
    check('URL 没后缀 + Content-Type',
          video_core.extension_for_url('http://x.test/a', 'image/png') == '.png')
    check('URL 没后缀也没 Content-Type → 兜底 .jpg',
          video_core.extension_for_url('http://x.test/a') == '.jpg')
    check('URL 的查询串不算后缀',
          video_core.extension_for_url('http://x.test/a?x=1.jpg') == '.jpg')


def test_download_poster():
    section('下载一张海报')
    d = mkdtemp()
    src = make_jpeg(os.path.join(d, 'a.jpg'))
    out = mkdtemp()
    url = 'file://' + src.replace(os.sep, '/')
    from pathlib import Path
    url = Path(src).as_uri()
    path = video_core.download_poster(url, out, '星穹计划-海报链接')
    check('文件落盘了', os.path.isfile(path), f"path={path!r}")
    check('文件名 = 命名规则 + 扩展名',
          os.path.basename(path) == '星穹计划-海报链接.jpg',
          f"got={os.path.basename(path)!r}")
    with open(path, 'rb') as f:
        data = f.read()
    with open(src, 'rb') as f:
        expect = f.read()
    check('内容一致', data == expect)

    try:
        video_core.download_poster('file:///no/such/file.jpg', out, 'x')
        check('下载失败应当抛异常', False, '没抛异常')
    except Exception:
        check('下载失败抛异常', True)


def test_default_dir():
    section('海报地址默认值')
    got = video_core.poster_default_dir('/work/清单.xlsx', '星穹计划')
    expect = os.path.join(os.path.dirname(os.path.abspath('/work/清单.xlsx')),
                          '星穹计划-poster')
    check('= 文档所在目录/<partname>-poster', got == expect, f"got={got!r}")

    jobs = video_core.build_poster_jobs(
        CSV_ROWS, 1, [(2, '海报链接')], '{partname}-{imgcol}')
    check('jobs: 数量', len(jobs) == 8, f"got={len(jobs)}")
    check('jobs: 文件名按模板', jobs[0] == ('http://x.test/a.jpg', '第01集-海报链接'),
          f"got={jobs[0]!r}")
    check('jobs: 空链接的行跳过',
          video_core.build_poster_jobs([['a', '']], 0, [(1, 'c')],
                                       '{partname}') == [])


# ---------------------------------------------------------------- 界面

def test_dialog():
    section('弹窗行为')
    d = mkdtemp()
    csv_path = write_csv(os.path.join(d, '清单.csv'))
    dlg = video_qt.PosterDialog(None)
    dlg.show()
    app.processEvents()
    try:
        check('海报弹窗是**非模态**的 (主窗口不被冻住)', not dlg.isModal())
        check('未分析前「开始下载」禁用', not dlg.download_btn.isEnabled())
        check('模板默认 {partname}-{imgcol}',
              dlg.template_edit.text() == '{partname}-{imgcol}',
              f"got={dlg.template_edit.text()!r}")

        # ---- 版面 (2026-11-04 用户要求) ----
        check('「开始分析」在「文档」这一行、「浏览」之后',
              abs(dlg.analyze_btn.y() - dlg.doc_browse_btn.y()) < 5
              and dlg.analyze_btn.x() > dlg.doc_browse_btn.x(),
              f"analyze=({dlg.analyze_btn.x()},{dlg.analyze_btn.y()}) "
              f"browse=({dlg.doc_browse_btn.x()},{dlg.doc_browse_btn.y()})")
        check('「命名来源」在「海报地址」前面 (同一行)',
              abs(dlg.clip_combo.y() - dlg.out_edit.y()) < 5
              and dlg.clip_combo.x() < dlg.out_edit.x(),
              f"clip=({dlg.clip_combo.x()},{dlg.clip_combo.y()}) "
              f"out=({dlg.out_edit.x()},{dlg.out_edit.y()})")
        check('「海报链接字段」**单独一行**, 在「海报命名规则」行之下',
              dlg.link_label.y() > dlg.template_edit.y(),
              f"link_y={dlg.link_label.y()} "
              f"template_y={dlg.template_edit.y()}")
        check('「海报链接字段」与「海报命名规则」不同行',
              abs(dlg.link_label.y() - dlg.template_label.y()) > 5,
              f"link_y={dlg.link_label.y()} "
              f"template_y={dlg.template_label.y()}")
        # ---- 标签文案 ----
        check('标签: 「命名来源」', dlg.clip_label.text() == '命名来源:',
              f"got={dlg.clip_label.text()!r}")
        check('标签: 「海报命名规则」',
              dlg.template_label.text() == '海报命名规则:',
              f"got={dlg.template_label.text()!r}")
        # ---- 2026-11-04 细微调整 ----
        check('「命名来源」下拉框够宽 (≥150px)',
              dlg.clip_combo.width() >= 150, f"got={dlg.clip_combo.width()}")
        check('「海报链接字段」那行够高 (≥38px)',
              dlg.link_scroll.height() >= 38, f"got={dlg.link_scroll.height()}")
        check('没有「文件名来源」下拉框了 (用户要求去掉)',
              not hasattr(dlg, 'part_combo'))

        dlg.doc_edit.setText(csv_path)
        dlg._on_analyze()
        check('分析后「开始下载」可用', dlg.download_btn.isEnabled())
        check('海报链接字段: 所有列都列出来',
              [name for name, _ in dlg.link_checks] == CSV_HEADERS,
              f"got={[name for name, _ in dlg.link_checks]!r}")
        checked = [name for name, cb in dlg.link_checks if cb.isChecked()]
        check('海报链接字段: 自动认出「海报链接」并勾上',
              checked == ['海报链接'], f"got={checked!r}")
        check('「命名来源」默认选中「剧名」 (决定文件夹名)',
              dlg.clip_combo.currentText() == '剧名',
              f"got={dlg.clip_combo.currentText()!r}")
        check('文件名来源自动挑中「集名」 (逐行不同的那一列)',
              dlg.part_column_name == '集名',
              f"got={dlg.part_column_name!r}")
        check('预览只显示前 5 行', dlg.model.rowCount() == 5,
              f"got={dlg.model.rowCount()}")
        check('预览列数 = 字段数', dlg.model.columnCount() == 4,
              f"got={dlg.model.columnCount()}")
        check('预览第一行 = 文档第一条数据',
              dlg.model.rows[0] == CSV_ROWS[0], f"got={dlg.model.rows[0]!r}")
        check('海报地址自动填 = 文档目录/<命名来源首行>-poster',
              dlg.out_edit.text() == os.path.join(d, '星穹计划-poster'),
              f"got={dlg.out_edit.text()!r}")
        check('状态行报出分析结果',
              '8' in dlg.status_label.text(), f"got={dlg.status_label.text()!r}")
        check('状态行报出「文件名取自哪一列」',
              '文件名取自' in dlg.status_label.text(),
              f"got={dlg.status_label.text()!r}")

        # ---- 改了命名来源 → 海报地址同步跟着变 ----
        dlg.clip_combo.setCurrentIndex(3)          # '时长' → 首行值 '90'
        check('改「命名来源」→ 海报地址**同步**跟着变',
              dlg.out_edit.text() == os.path.join(d, '90-poster'),
              f"got={dlg.out_edit.text()!r}")
        dlg.clip_combo.setCurrentIndex(0)
        check('改回「partname」→ 地址也跟着回来',
              dlg.out_edit.text() == os.path.join(d, '星穹计划-poster'),
              f"got={dlg.out_edit.text()!r}")

        # ---- 勾多个链接字段 ----
        dlg.link_checks[3][1].setChecked(True)      # 把「时长」也勾上
        check('可以勾多个海报链接字段',
              [n for n, cb in dlg.link_checks if cb.isChecked()]
              == ['海报链接', '时长'])

        # 改了文档路径 → 之前的分析作废 (否则拿旧文档去下载)
        dlg.doc_edit.setText(csv_path + '.csv')
        check('手改文档路径 → 分析作废 (开始下载禁用)',
              not dlg.download_btn.isEnabled())
        check('手改文档路径 → 预览清空', dlg.model.rowCount() == 0)
        check('手改文档路径 → 勾选框清空',
              dlg.link_checks == [], f"got={dlg.link_checks!r}")

        # 改「首行为字段名」→ 读法变了 → 分析作废
        dlg.doc_edit.setText(csv_path)
        dlg._on_analyze()
        check('重新分析后又开始下载可用', dlg.download_btn.isEnabled())
        dlg.header_check.setChecked(False)
        check('改「首行为字段名」→ 分析作废 (开始下载禁用)',
              not dlg.download_btn.isEnabled())
    finally:
        dlg.close()


def test_dialog_download():
    section('下载全链路 (file://)')
    d = mkdtemp()
    out = mkdtemp()
    img1 = make_jpeg(os.path.join(d, 'a.jpg'), b'AAA' + b'x' * 50)
    img2 = make_jpeg(os.path.join(d, 'b.jpg'), b'BBB' + b'x' * 50)
    img3 = make_jpeg(os.path.join(d, 'c.jpg'), b'CCC' + b'x' * 50)
    from pathlib import Path
    csv_path = os.path.join(d, '清单.csv')
    with open(csv_path, 'w', encoding='utf-8-sig', newline='') as f:
        f.write('partname,竖版海报,横版海报\n')
        f.write('星穹计划,%s,%s\n' % (Path(img1).as_uri(), Path(img3).as_uri()))
        f.write('天启纪元,%s,\n' % Path(img2).as_uri())

    dlg = video_qt.PosterDialog(None)
    try:
        dlg.doc_edit.setText(csv_path)
        dlg._on_analyze()
        checked = [n for n, cb in dlg.link_checks if cb.isChecked()]
        check('两个海报链接字段都自动认出并勾上',
              checked == ['竖版海报', '横版海报'], f"got={checked!r}")
        dlg.out_edit.setText(out)
        dlg._on_download()
        # 等下载线程跑完
        deadline = time.time() + 20
        while dlg._downloading and time.time() < deadline:
            app.processEvents()
            time.sleep(0.02)
        check('下载结束', not dlg._downloading)
        check('成功 3 张 (2 行 × 2 字段, 有一个空格跳过)',
              dlg._download_ok == 3, f"got={dlg._download_ok}")
        check('失败 0 张', dlg._download_failed == 0,
              f"got={dlg._download_failed}")
        names = sorted(os.listdir(out))
        check('落盘文件名按命名规则 (imgcol = 各列自己的列名)',
              names == ['天启纪元-竖版海报.jpg', '星穹计划-横版海报.jpg',
                        '星穹计划-竖版海报.jpg'],
              f"got={names!r}")
        check('状态行报成功数', '成功' in dlg.status_label.text(),
              f"got={dlg.status_label.text()!r}")
    finally:
        dlg.close()


def test_clipname_vs_partname():
    """命名来源 (文件夹) 与 文件名来源 (逐行不同) 必须分开。

    2026-11-04 用户踩过: 之前的实现把两者合成一个字段 → 文件名用了
    每行都一样的 clipname → 所有海报算出同一个文件名 → 后下的覆盖先下的。
    """
    section('命名来源 vs 文件名来源')
    d = mkdtemp()
    out = mkdtemp()
    img = make_jpeg(os.path.join(d, 'a.jpg'), b'Z' * 50)
    from pathlib import Path
    url = Path(img).as_uri()
    csv_path = os.path.join(d, '清单.csv')
    with open(csv_path, 'w', encoding='utf-8-sig', newline='') as f:
        f.write('clipname,partname,海报链接\n')
        for i in range(1, 4):
            f.write('星穹计划,第%02d集,%s\n' % (i, url))

    dlg = video_qt.PosterDialog(None)
    try:
        dlg.doc_edit.setText(csv_path)
        dlg._on_analyze()
        check('「命名来源」认到 clipname 列 (决定文件夹名)',
              dlg.clip_combo.currentText() == 'clipname',
              f"got={dlg.clip_combo.currentText()!r}")
        check('「文件名来源」认到 partname 列 (不是 clipname!)',
              dlg.part_column_name == 'partname',
              f"got={dlg.part_column_name!r}")
        check('海报地址用 clipname 的值',
              dlg.out_edit.text() == os.path.join(d, '星穹计划-poster'),
              f"got={dlg.out_edit.text()!r}")

        dlg.out_edit.setText(out)
        dlg._on_download()
        deadline = time.time() + 20
        while dlg._downloading and time.time() < deadline:
            app.processEvents()
            time.sleep(0.02)
        names = sorted(os.listdir(out))
        check('文件名用 partname (逐行不同 → 不会互相覆盖)',
              names == ['第01集-海报链接.jpg', '第02集-海报链接.jpg',
                        '第03集-海报链接.jpg'],
              f"got={names!r}")
        check('三张都在 (没被覆盖掉)', len(names) == 3, f"got={len(names)}")
    finally:
        dlg.close()


def test_pause_resume():
    section('下载中可暂停')
    import queue as _queue
    import threading
    d = mkdtemp()
    out = mkdtemp()
    img = make_jpeg(os.path.join(d, 'a.jpg'), b'P' * 50)
    from pathlib import Path
    url = Path(img).as_uri()

    # --- 工作线程: 暂停标志没 set → 一张都不下; set 回来 → 全下完 ---
    jobs = [(url, 'a'), (url, 'b'), (url, 'c')]
    pause = threading.Event()
    pause.clear()                      # 暂停中
    cancel = threading.Event()
    q: _queue.Queue = _queue.Queue(maxsize=20)
    thread = threading.Thread(
        target=video_qt._poster_worker,
        args=(jobs, out, cancel, pause, q), daemon=True)
    thread.start()
    time.sleep(0.6)
    check('暂停中 → 一张都没下', q.qsize() == 0, f"qsize={q.qsize()}")
    check('暂停中 → 目录是空的', os.listdir(out) == [],
          f"got={os.listdir(out)!r}")
    pause.set()                        # 继续
    thread.join(10)
    check('继续后全下完', len(os.listdir(out)) == 3,
          f"got={os.listdir(out)!r}")

    # --- 按钮: 开始下载 → 下载中 → (点一下) 继续下载 → (再点) 下载中 ---
    dlg = video_qt.PosterDialog(None)
    try:
        check('下载前按钮是「开始下载」',
              dlg.download_btn.text() == '开始下载',
              f"got={dlg.download_btn.text()!r}")
        dlg._downloading = True
        dlg._on_download_btn_click()
        check('下载中点一下 → 变成「继续下载」',
              dlg.download_btn.text() == '继续下载',
              f"got={dlg.download_btn.text()!r}")
        check('暂停时状态行报「已暂停」',
              '暂停' in dlg.status_label.text(),
              f"got={dlg.status_label.text()!r}")
        dlg._on_download_btn_click()
        check('再点一下 → 变回「下载中」',
              dlg.download_btn.text() == '下载中',
              f"got={dlg.download_btn.text()!r}")
        dlg._downloading = False
    finally:
        dlg.close()


def test_parallel_download():
    """3 张**并行**下载 (2026-11-04 用户要求: 别再一张一张串行下)。"""
    section('并行下载 (3 张同时)')
    import queue as _queue
    import threading
    # ⚠️ 这个功能的并行度常量叫 `DOWNLOAD_PARALLEL` (2026-12-04 改名) ——
    #    以前它叫 `POSTER_PARALLEL`, 和「人物海报」的同名 → 后定义的赢,
    #    「人物海报」的并行度被悄悄改成了 3。
    check('并行度是 3', video_qt.DOWNLOAD_PARALLEL == 3,
          f"got={video_qt.DOWNLOAD_PARALLEL}")

    out = mkdtemp()
    jobs = [('http://x.test/1.jpg', 'p1'),
            ('http://x.test/2.jpg', 'p2'),
            ('http://x.test/3.jpg', 'p3')]

    # 假下载: 三张**都到齐**才放行 (barrier)。串行的话第一张会等到
    # 超时炸掉 → 测试红。
    barrier = threading.Barrier(3, timeout=5)
    live = []
    peak = {'n': 0}
    count_lock = threading.Lock()          # 别跟 fake 的 lock 参数重名

    def fake_download(url, output_dir, base_name, timeout=30.0,
                     taken=None, lock=None):
        with count_lock:
            live.append(url)
            peak['n'] = max(peak['n'], len(live))
        try:
            barrier.wait()
        finally:
            with count_lock:
                live.remove(url)
        return os.path.join(output_dir, base_name + '.jpg')

    real = video_qt.download_poster
    video_qt.download_poster = fake_download
    try:
        cancel = threading.Event()
        pause = threading.Event()
        pause.set()
        q: _queue.Queue = _queue.Queue(maxsize=20)
        thread = threading.Thread(
            target=video_qt._poster_worker,
            args=(jobs, out, cancel, pause, q), daemon=True)
        thread.start()
        thread.join(20)
        msgs = []
        while not q.empty():
            msgs.append(q.get())
        items = [m for m in msgs if m[0] == 'poster_item']
        done = [m for m in msgs if m[0] == 'poster_done']
        check('三张都报告完成', len(items) == 3, f"got={len(items)}")
        check('有一条 poster_done', len(done) == 1, f"got={len(done)}")
        check('全部成功', done and done[0][1][0] == 3,
              f"got={done[0][1] if done else None}")
        check('**同时**下了 3 张 (barrier 三个都到齐才放行)',
              peak['n'] == 3, f"peak={peak['n']}")
        check('进度号是 1..3', sorted(m[1][0] for m in items) == [1, 2, 3],
              f"got={sorted(m[1][0] for m in items)}")
    finally:
        video_qt.download_poster = real


def test_duplicate_names():
    """重名自动加后缀 (2026-11-04 用户要求)。"""
    section('重名加后缀')
    d = mkdtemp()
    out = mkdtemp()
    img = make_jpeg(os.path.join(d, 'a.jpg'), b'D' * 50)
    from pathlib import Path
    url = Path(img).as_uri()

    # --- 磁盘上已经有同名文件 → 让开 ---
    existing = os.path.join(out, '重复-海报链接.jpg')
    with open(existing, 'wb') as f:
        f.write(b'old')
    path = video_core.download_poster(url, out, '重复-海报链接')
    check('磁盘上已有同名 → 加 _1 后缀',
          os.path.basename(path) == '重复-海报链接_1.jpg',
          f"got={os.path.basename(path)!r}")
    check('原文件没被动过',
          open(existing, 'rb').read() == b'old')

    # --- 后缀按顺序找**第一个空位** (不链式: a_1 → a_1_1) ---
    with open(os.path.join(out, '链式-海报链接.jpg'), 'wb') as f:
        f.write(b'old')
    with open(os.path.join(out, '链式-海报链接_1.jpg'), 'wb') as f:
        f.write(b'old')
    path2 = video_core.download_poster(url, out, '链式-海报链接')
    check('已有 a 和 a_1 → 用 a_2 (不链式)',
          os.path.basename(path2) == '链式-海报链接_2.jpg',
          f"got={os.path.basename(path2)!r}")

    # --- unique_poster_path 会把名字**占住** ---
    taken: set = set()
    p1 = video_core.unique_poster_path(out, '占位', '.jpg', taken)
    p2 = video_core.unique_poster_path(out, '占位', '.jpg', taken)
    check('同批次里第二个让开',
          os.path.basename(p1) == '占位.jpg'
          and os.path.basename(p2) == '占位_1.jpg',
          f"got={[os.path.basename(p1), os.path.basename(p2)]!r}")
    check('占用的名字记进了 taken', taken == {'占位.jpg', '占位_1.jpg'},
          f"got={taken!r}")

    # --- 同一批里两行算出同一个名字 → 落两个文件 (不覆盖) ---
    csv_path = os.path.join(d, '清单.csv')
    with open(csv_path, 'w', encoding='utf-8-sig', newline='') as f:
        f.write('剧名,集名,海报链接\n')
        f.write('星穹计划,第01集,%s\n' % url)
        f.write('星穹计划,第01集,%s\n' % url)      # 同一个 partname!
    out2 = mkdtemp()
    dlg = video_qt.PosterDialog(None)
    try:
        dlg.doc_edit.setText(csv_path)
        dlg._on_analyze()
        dlg.out_edit.setText(out2)
        dlg._on_download()
        deadline = time.time() + 20
        while dlg._downloading and time.time() < deadline:
            app.processEvents()
            time.sleep(0.02)
        names = sorted(os.listdir(out2))
        # 两行的集名一样 → 「逐行不同」那一列挑不到 → 退回剧名 →
        # 两行算出同一个文件名 → 第二个自动加后缀
        check('同名的两个 → 第二个加后缀, 两个文件都在',
              names == ['星穹计划-海报链接.jpg', '星穹计划-海报链接_1.jpg'],
              f"got={names!r}")
        check('成功 2 张', dlg._download_ok == 2, f"got={dlg._download_ok}")
    finally:
        dlg.close()


def test_main_window_button():
    section('主窗口按钮')
    win = video_qt.MainWindow()
    win.show()
    app.processEvents()
    try:
        check('主窗口有「下载海报」按钮', hasattr(win, 'poster_btn'))
        # 2026-11-28 (用户要求): 「下载海报」入口**隐藏** —— 代码保留
        # (PosterDialog / open_poster_dialog 都还在, 随时能接回去)。
        check('「下载海报」按钮**已隐藏** (入口关闭, 代码保留)',
              not win.poster_btn.isVisible(),
              f"visible={win.poster_btn.isVisible()}")
        check('「下载海报」文字',
              win.poster_btn.text() == '下载海报',
              f"got={win.poster_btn.text()!r}")
        # 不需要先扫描 —— 没扫描结果也能开弹窗
        opened = []

        class _FakeDialog(QDialog):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                opened.append(self)

            def show(self):
                super().show()      # 真显示 —— 否则 close() 不会触发 finished

        real = video_qt.PosterDialog
        video_qt.PosterDialog = _FakeDialog
        try:
            win._on_poster_btn_click()
            check('没有扫描结果也能开弹窗', bool(opened))
            check('弹窗是**非模态**的', not win._poster_dialog.isModal())
            win._on_poster_btn_click()
            check('再点一次按钮 → 不开第二个 (只叫到前面)',
                  len(opened) == 1, f"opened={len(opened)}")
        finally:
            video_qt.PosterDialog = real

        # 先把假弹窗关掉 (它的 close 会清掉引用)
        win._poster_dialog.close()
        app.processEvents()
        check('关掉弹窗 → 引用清空 (下次点按钮重新开一个)',
              win._poster_dialog is None)

        # ---- 真弹窗: 开着的时候主界面不该被冻住 ----
        win.open_poster_dialog()
        app.processEvents()
        check('真弹窗开着时没有模态窗口挡着主界面',
              app.activeModalWidget() is None,
              f"got={app.activeModalWidget()!r}")
        check('真弹窗是**非模态**的', not win._poster_dialog.isModal())
        check('主窗口仍然可交互', win.isEnabled())
        check('路径框仍然能编辑', win.path_edit.isEnabled())

        # 海报弹窗开着的时候, 主窗口照样能扫一遍
        real_ffprobe = video_qt.run_ffprobe
        video_qt.run_ffprobe = lambda path: {
            "streams": [
                {"codec_type": "video", "codec_name": "h264",
                 "width": 1920, "height": 1080, "r_frame_rate": "30/1",
                 "bit_rate": "32000000"},
                {"codec_type": "audio", "codec_name": "aac",
                 "channels": 2, "sample_rate": "48000"},
            ],
            "format": {"duration": "120.0", "size": "100000000",
                       "format_name": "mp4"},
        }
        try:
            src_dir = mkdtemp()
            with open(os.path.join(src_dir, 'a.mp4'), 'wb') as f:
                f.write(b'x')
            win.path_edit.setText(src_dir)
            win._start_scan()
            end = time.time() + 15
            while win.scanning and time.time() < end:
                app.processEvents()
                time.sleep(0.005)
            app.processEvents()
            check('海报弹窗开着时, 主窗口照样能扫完', not win.scanning)
            check('扫描结果进了主表格', win.model.rowCount() == 1,
                  f"got={win.model.rowCount()}")
        finally:
            video_qt.run_ffprobe = real_ffprobe
        win._poster_dialog.close()
    finally:
        win.close()


def main() -> int:
    orig_warning = QMessageBox.warning
    orig_critical = QMessageBox.critical
    orig_question = QMessageBox.question
    QMessageBox.warning = stub_msgbox('warning')
    QMessageBox.critical = stub_msgbox('critical')
    QMessageBox.question = stub_msgbox('question')
    try:
        test_read_csv()
        test_read_xlsx()
        test_bad_format()
        test_guess_columns()
        test_multi_link_jobs()
        test_render_filename()
        test_extension()
        test_download_poster()
        test_default_dir()
        test_dialog()
        test_dialog_download()
        test_clipname_vs_partname()
        test_pause_resume()
        test_parallel_download()
        test_duplicate_names()
        test_main_window_button()
    finally:
        QMessageBox.warning = orig_warning
        QMessageBox.critical = orig_critical
        QMessageBox.question = orig_question
        cleanup_tmpdirs()

    print()
    if _failures:
        print(f"✗ {len(_failures)} 条断言失败")
        return 1
    print("✓ 全部通过")
    return 0


if __name__ == '__main__':
    sys.exit(main())
