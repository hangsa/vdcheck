# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**视频码率检查器** (Video Bitrate Checker) — a Chinese-language PySide6 desktop app that scans a directory of video files (or files dropped onto the window), calls `ffprobe` on each, and flags which files meet a user-configured bitrate threshold (default 30000 kbps) **and** sample-rate threshold (default 48 kHz). Users can then move all passing — or all scanned — files to a destination folder. A secondary "定帧截图" (fixed-timestamp screenshot) dialog extracts frames at chosen timestamps for eyeball comparison.

The GUI was Tkinter (v3.3) until v4.0 replaced it with PySide6 / `QTableView`. That rewrite lived on the `refactor/qtableview` branch and was fast-forward-merged into `main` (branch deleted) — **`main` is the PySide6 line, currently v4.5** (v4.0 = the Qt rewrite, v4.1 = 定帧截图的「查看已有截图」, v4.2 = 「下载海报」, v4.3 = 定帧截图的「删除时间点」与「逆时间点」, v4.4 = 定帧截图的「清除截图」, v4.5 = 定帧截图的「使用 GPU」+ 两条路并行 + 「下载海报」入口隐藏 + 按钮右移 100px + **「人物海报」**). The behavioral spec lives in `docs/产品文档.md` and is framework-agnostic — it is the acceptance baseline.

## Running

```bash
pip install PySide6
python video_checker.py
```

`ffprobe` is required. The app prefers a bundled copy at `ffprobe/ffprobe.exe` (used when frozen by PyInstaller, located via `sys._MEIPASS`) and falls back to `ffprobe` on `PATH` (via `shutil.which`).

On a headless machine, set `QT_QPA_PLATFORM=offscreen` (the assertion scripts do this for you).

## Building (Windows only)

`build.bat` produces a self-contained `dist/视频码率检查器.exe` with PySide6 and `ffprobe` (plus its DLLs) bundled in. Steps: (1) check Python is **3.10+** (a real version comparison, not just "is python there"), (2) download FFmpeg from BtbN/FFmpeg-Builds into `ffprobe/` if not present, (3) `pip install PySide6 pyinstaller`, (4) clean `build/` and `dist/`, (5) run `pyinstaller video_checker.spec`. To rebuild manually:

```cmd
pip install PySide6 pyinstaller
pyinstaller video_checker.spec
```

There is no equivalent macOS/Linux build script — `build.bat` is Windows-only (relies on `cmd` builtins + `powershell`). For dev on those platforms, just `python video_checker.py`.

`video_checker.spec` packs the `ffprobe/` directory via `get_ffprobe_data()`, the **`models/` directory** (the YuNet face model) via `get_models_data()`, and OpenCV via `get_opencv_data()` (`collect_all('cv2')` — cv2's dynamic deps are **not** fully caught by PyInstaller's default hooks; one missing `.dll` = the exe crashes on startup). It also declares a `PYSIDE6_EXCLUDES` list of PySide6 modules the app doesn't use.

`build.bat` installs `opencv-contrib-python-headless>=4.8,<5` (the **contrib** package; and **<5** — OpenCV 5 removed `CascadeClassifier` and the bundled Haar XMLs). ⚠️ The *contrib* justification is **stale** (2026-12-04): it was "the main package has no `TrackerKCF`", but the implementation **never calls an OpenCV tracker** — the 「出现时间最长」 statistic comes from geometric track merging (`should_merge_tracks`), not from `TrackerKCF`. contrib is a superset, so installing it still works; the **`<5`** constraint is the real one (the Haar fallback needs `CascadeClassifier` + `cv2/data/*.xml`). A failed OpenCV install **must not** fail the build: 「人物海报」 then shows a 「需要 OpenCV」 box and everything else works. The excludes were verified against the *link-time* dependency graph (`otool -L`): `QtWidgets` links only `QtCore` + `QtGui` — **not** `QtNetwork`. What the excludes actually buy: `QtNetwork`'s extension module and its `tls` / `networkinformation` plugin families (OpenSSL backends) drop out of the bundle. The Qt C++ frameworks that survive (e.g. `QtSvg`, `QtQml`) come in via **plugins**, which Python-module excludes cannot remove.

## Testing

No permanent test suite. Feature work is accompanied by a one-off assertion script in `docs/superpowers/specs/<date>-<topic>-assertions.py` that exits 0 on success. Run from the project root, e.g.:

```bash
QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-10-27-qt-table-assertions.py
```

Run **every** script before claiming a change is done:

```bash
for f in docs/superpowers/specs/*-assertions.py; do QT_QPA_PLATFORM=offscreen python3 "$f" >/dev/null || echo "FAIL $(basename $f)"; done
```

The pure functions in `video_core.py` (`parse_video_info`, `parse_threshold`, `format_duration`, `format_file_size`, `format_title`, `truncate_text`, `scan_video_files`, `run_ffprobe_many`, `parse_snapshot_filename`, `scan_existing_snapshots`, `match_snapshots`, `time_token_sort_key`, `unique_snapshot_paths`, `read_tabular_document`, `guess_clipname_column`, `guess_link_columns`, `guess_partname_column`, `unique_poster_path`, `is_reverse_token`, `strip_reverse_marker`, `actual_seconds_for_token`, `render_filename`, `extension_for_url`, `poster_default_dir`, `build_poster_jobs`, `download_poster`, `audio_codec_display`, `folder_name_for`, `moved_file_name`, `_cell_fg`, `_extract_sort_key`, `_next_sort_state`, `_header_text_with_arrow`) are the testable seam — import them directly, no fixtures needed.

`video_poster.py` has its own seam — all the **pure** functions work **without
OpenCV installed**: `is_scene_cut`, `composition_score`, `sharpness_score`,
`brightness_score`, `contrast_score`, `clutter_score`, `subject_score`,
`frame_score`, `should_merge_tracks`, `merge_tracks`, `frames_similar`,
`select_best`, `sample_interval_seconds`, `poster_filename`, `poster_dest_for`.
The OpenCV-dependent ones (`detect_faces`, `frame_metrics`, `analyze_video`,
`extract_frame_at`, `iter_sampled_frames`) need `opencv-contrib-python-headless`. `video_checker.py` re-exports them so older scripts that do `from video_checker import X` still work.

## Architecture

Four modules, ~7k lines total:

| File | Role |
|---|---|
| `video_core.py` (1707) | Pure logic. **No Qt, no Tk.** |
| `video_poster.py` (710) | 「人物海报」feature logic. **No Qt** — but needs **OpenCV** (see below). |
| `video_qt.py` (4525) | The whole Qt GUI: models, main window, snapshot dialog, poster dialog, zoom window. |
| `video_checker.py` (39) | Entry point + re-exports of `video_core` names. **CRLF line endings.** |

`video_poster.py` is **separate from `video_core.py` on purpose**: `video_core` is
「generic computation」, `video_poster` is **one whole feature** (detect → score →
track → select). It would bloat `video_core` by thousands of lines. It is also the
**only** module that needs OpenCV — and it must stay **importable without OpenCV**
(so the GUI can start and show 「需要 OpenCV」 instead of crashing).

**Video analysis** (`video_core.py`, pure functions, testable in isolation):
- `scan_video_files(directory, recursive)` — enumerates files matching `VIDEO_EXTENSIONS` (36 extensions, case-insensitive; `os.walk` when recursive, `os.listdir` otherwise, unsorted)
- `run_ffprobe(file_path)` — invokes ffprobe with a 30s timeout, returns parsed JSON or `None`. Hides the console window via `STARTUPINFO`/`CREATE_NO_WINDOW`, **guarded by `sys.platform == 'win32'`** (before 2026-10-27 there was **no** guard — the worker thread died on macOS/Linux)
- `extract_frame(input_path, seconds, output_path, backend=None)` — ffmpeg, writes a **640px-wide PNG**. `backend` is an optional `HwBackend` (GPU hardware decode); `None` = the pure-CPU path. A GPU attempt that fails is retried on the CPU — see the "GPU 硬件解码" section below
- `format_frame_rate(fps)` → the frame-rate **display** string: 3 decimals with trailing zeros stripped (at least 2 decimals) — `23.976` / `29.97` / `59.94` / `25.00`. Two decimals would render NTSC's `24000/1001` as **23.98**, a rate that does not exist (the user reported it 2026-11-04); 29.97 and 59.94 are exact at two decimals, only 23.976 loses information. `frame_rate_fps` keeps the raw float (sorting + the timepoint math are unaffected).
- `parse_video_info(data, full_path, base_path, bitrate_std, sample_rate_std)` — extracts resolution, fps, bitrate (prefers stream-level over format-level), codecs, channels, sample rate, duration, size, container format, and relative path into a `VideoInfo` dataclass. `is_passing` requires **both** `bitrate_kbps >= bitrate_std` AND `sample_rate_passing` (no audio stream counts as passing)
- `parse_threshold(text)` — parses a threshold; rejects non-positive **and** `inf`/`nan`
- `truncate_text(text, col_width, measure)` — pixel-level truncation ending in three ASCII dots (not `…`)
- `parse_snapshot_filename(name)` → `(base, token)` | `None` — parses a screenshot filename `{title}_t{idx}_{HH-MM-SS-FF}.png` back into its parts. The token part may carry an **`R` prefix** (`…_t3_R00-01-00-00.png`) = a reverse timepoint (counted from the end); the marker is kept in the returned token so the type survives the round trip. The regex is **greedy + backtracking**, so it takes the **rightmost** `_t<digits>_` — exactly symmetric to the writer in `video_qt._snapshot_worker`. The token comes back in `:` form (`'00:00:07:24'`), matching the timepoint input boxes
- `scan_existing_snapshots(output_dir, progress=None)` → `list[SnapshotFile]` — first level only, **never creates the directory** (directory creation has exactly one gate: `ensure_snapshot_dir`). The optional `progress(done, total)` callback fires per file — on a network drive the per-file `getmtime` round-trips are slow enough that the UI needs to know
- `match_snapshots(files, base)` → `{token: SnapshotFile}` — picks one file per (video, timepoint); same timepoint twice → the **newer mtime** wins
- `time_token_sort_key(token)` → `(h, m, s, frame)` — numeric sort, because string sort puts `00:10` before `00:02`. Strips the reverse `R` marker first
- `is_reverse_token(token)` / `strip_reverse_marker(token)` — the `R` marker of a reverse timepoint (from the end); `parse_time_token` strips it automatically
- `actual_seconds_for_token(token, fps, duration_seconds)` → the **actual** capture moment: forward = the entered value, reverse = `duration_seconds - entered`. Raises `ValueError` when a reverse timepoint is beyond the video's length (that one cell fails)
- `DEFAULT_BITRATE_KBPS = 30000` / `DEFAULT_SAMPLE_RATE_KHZ = 48` live **here** — core is the single home; the GUI layer imports them

**Data model** — `VideoInfo` dataclass holds all display fields (`rel_path`, `title`, `resolution`, `frame_rate`, `bitrate_kbps`, `video_codec`, `audio_codec`, `audio_codec_tag_raw`, `audio_channels`, `audio_sample_rate`, `duration`, `file_size`, `container_format`), plus thresholds (`bitrate_std`, `sample_rate_std`), pass flags (`is_passing`, `sample_rate_passing`), `full_path` (used by the mover) and `duration_seconds` (the **raw** length — reverse timepoints need it; the display string `duration` would lose the fraction).

**Table** — `VideoTableModel(QAbstractTableModel)` + `QTableView`. The table area contains **no native child windows** — that is the root fix for "restore from taskbar shows a black table area" (a Qt top-level window is rendered offscreen and blitted once, so there is no half-painted intermediate state).

- Columns are declared once in `VIDEO_COLUMNS: list[ColumnSpec]` (12 columns: 序号 / title / resolution / frame_rate / bitrate / spec / audio_channels / audio_sample_rate / color / duration / file_size / result). `ColumnSpec.key is None` means the 序号 column.
  - ⚠️ **规格列 = 容器 / 视频编码 / 音频编码 三段** (2026-12-08 用户定的最终形态)。中间试过把音频拆成单独的「音频格式」列, **又收回去了** —— 12 列, 规格列宽 160 → **195px**。
  - ⚠️ **ipcm 前缀**: 音频是 PCM 且**原始** `codec_tag_string` 是 `'ipcm'` 时, 音频编码名从 `'pcm_s16le'` 改成 **`'ipcm_s16le'`** (`video_core.audio_codec_display(audio_codec, codec_tag_raw)`)。把「容器标签」这一层编进编码名 —— 未压缩音轨一眼看得出来。为什么加宽: `ipcm_` 多 4 个字符 → 最长的一条是 `'matroska / h264 / ipcm_s16le'` (实测 182px), 160 的预算 150 装不下 → 会截成 `'... / ipcm_s16...'`。列宽总和 1347 → **1382px** (窗口仍是 1440, 视口 ~1428px, 余量 46px)。
- **Coloring** goes through `Qt.ForegroundRole` → the pure `video_core._cell_fg(info, key)`:
  - Passing rows → all cells use `FG_PASS` (`#228B22` green)
  - Failing rows → only the specific failing cells turn `FG_FAIL` (`#DC143C` red): always `title` and `result`; plus `bitrate` if `bitrate_kbps < bitrate_std`, plus `audio_sample_rate` if sample-rate check failed, plus **`spec` if the audio tag is `ipcm`** (uncompressed PCM — 2026-12-08 user rule; the audio info lives in the spec column, so that cell is the one that turns red). Other cells return `None` so Qt uses the palette default (never hard-coded black).
  - ⚠️ **`ipcm` = 不达标 (第三条判据)** — `video_core.IPCM_TAG` = `'ipcm'`: the ISO/IEC 23003-5 **generic integer PCM** tag (what QuickTime/MOV writes) → an **uncompressed** audio track (48 kHz/16-bit/stereo ≈ 1536 kbps raw vs AAC's 128–320 kbps) → not a deliverable. It makes the row fail (`is_passing`) and turns the **规格** cell red. The check uses the **raw** `codec_tag_string` (`VideoInfo.audio_codec_tag_raw`) — a TS stream's `[15][0][0][0]` is **not** ipcm.
  - The 序号 column returns `None` for `ForegroundRole` — **never colored**, not even on passing rows.
- **Truncation** happens in the model's `data()` via `QFontMetrics(ui_font()).horizontalAdvance`; `TruncatingDelegate` sets `textElideMode = Qt.ElideNone` so Qt does not elide a second time (Qt's default is a single `…`, the spec wants three ASCII dots).
- **Tooltip** via `Qt.ToolTipRole`: the full text is returned **only when it differs from the truncated text** — untruncated cells get no tooltip.
- **Alignment**: exactly two kinds — `title` left (`Qt.AlignLeft | Qt.AlignVCenter`), everything else centered. Applied through `Qt.TextAlignmentRole` in both `data()` and `headerData()` (`QHeaderView` reads the model's alignment role).
- **Sorting**: `on_header_clicked` → `_next_sort_state` (three-state cycle: none → asc → desc → none; switching column resets to ascending) → `_apply_sort`, which uses Python's stable `list.sort` with `_extract_sort_key`. Non-sortable columns do **nothing at all** (not even a cursor change). After sorting, `changePersistentIndex` keeps the view's current/selection pointing at the same file.
- **Column widths are owned by Python**: the model holds `_widths: dict[int, int]`. The view pushes user drags back via `header.sectionResized` → `model.set_column_width()`, which re-truncates and emits `headerDataChanged` + `dataChanged`. Minimum width is 20px; the 序号 column is `QHeaderView.Fixed` at 45px, the rest are `Interactive`.
- `setShowGrid(False)`, `setSortingEnabled(False)` (Qt's own sort indicator is not used — the arrow is a **suffix of the header text**, see `_header_text_with_arrow`).

**App** — `MainWindow(QMainWindow)`:
- Row 1: path entry + 浏览 + 子文件夹 checkbox + 开始检测 button. The button is **three-state** (2026-11-04): `开始检测` → `检测中` → (click) **暂停** → `继续检测` → (click) resume → `检测中` → `开始检测`. A separate `threading.Event` (`_scan_pause`) pauses the worker **between files**. On resume: if the target is unchanged (same path *and* same dragged-in file list) **the same worker is woken up** — the already-tested files are **not** re-tested; if the path changed or the records were cleared while paused, the old worker is cancelled and a **fresh round starts automatically** (`_scan_restart` → `_scan_complete` → `_start_scan`) — restarting the worker directly would double-report the file it is currently on. Clicking the running button used to **cancel** the scan; now it pauses (cancel is left to closing the window, like the snapshot / poster dialogs).
- **「开始检测」= continue, not restart** (2026-11-04, after the user hit the gap): an idle click on 开始检测 **keeps the results and skips the already-tested files** when the path is unchanged and the records are still there (`continue_scan=True` → `ScanWorker(skip_paths=…)` skips those paths, `_begin_scan` does *not* clear `video_results` / the model). Only a changed path or a cleared record set starts over. To re-scan the same folder, press 清除记录 first.
- Row 2: 码率标准 + 采样率标准 inputs on the left; **清除记录 → 定帧截图 → 下载海报** in that order at the row's right end (定帧截图 was moved after 清除记录 on 2026-11-03 — it used to sit next to the kHz label; 下载海报 was added after it on 2026-11-04), then a **172px** trailing spacing (the row's right margin; it was **272px** until 2026-11-30, when the user asked for 清除记录 and 定帧截图 to move **100px to the right** → 272 − 100 = 172 → both buttons shift right by exactly 100 px). ⚠️ The trailing spacing existed so the row's rightmost button would align with Row 1's path-entry right edge — **that alignment is now intentionally broken** (it was the only purpose of the 272 px value). All three buttons are kept as attributes (`self.clear_btn` / `self.snapshot_btn` / `self.poster_btn`) so the order is assertable. **The 「下载海报」button is `hide()`n (2026-11-28, user request) — the entry is closed but the code is kept** (`PosterDialog`, `open_poster_dialog`, `_on_poster_btn_click` all still exist); remove the `.hide()` call to bring the entry back
- Center: `QTableView` with the 13 columns above
- Bottom: 迁移地址 + 浏览 + **「拼接文件夹」勾选项** + 移动达标文件 + 移动全部文件
  - ⚠️ **「拼接文件夹」** (2026-12-10 用户要求): 勾上以后, **移动**时把目标文件名的前面拼上「所属子文件夹名-」 (`第1集-a.mp4`)。**默认不勾** (改名是破坏性的)。「所属子文件夹名」= **相对扫描根**的那一段的**最后一级** (`video_core.folder_name_for`); **扫描根下的文件没有子文件夹 → 不改名**。纯函数 `video_core.moved_file_name(info, prefix_folder)` 算目标文件名, `MainWindow._get_unique_dest(src, dest_dir, new_name)` 拿它去做重名去重 (`_1` 后缀)。⚠️ `_split_path()` 自己拆路径 —— `os.path.basename` 在 macOS 上**不认 '\\'**, 拿 Windows 路径做测试会整条路径都变成「文件名」(同 `format_title` 用 ntpath 的理由)
- Status bar: a single `QStatusBar` line. Terminal states append the tally via `set_status(text, with_counts=True)` → `检测完成：共 10 · 达标 8 · 不达标 2`; intermediate states (就绪 / 正在检测... (3/10) a.mp4) show only the progress text. The "共 N" in the tally counts **results produced**; the M in "已完成 N/M" is the **total files found** — different sources, not a contradiction.
- `<Control-o>` opens the browse-folder dialog — **the only shortcut in the app**
- Drag-and-drop: the window `setAcceptDrops(True)` and an `eventFilter` is installed on `view.viewport()` and `view.horizontalHeader()`, so the **whole table area** (header + body) accepts drops. Paths come from `event.mimeData().urls()` → `toLocalFile()`. The drop fills the path box with `os.path.normpath(dirname(first file))` — **not** `replace('/', '\\')`, which turned `/var/...` into `\var\...` on macOS/Linux and broke the path.
- **Dragging a FOLDER works too** (2026-12-10 user request) — `_on_file_drop` splits the dropped paths into **directories** and files: a dropped directory is expanded with `scan_video_files(dir, True)` (**recursive**), the 「子文件夹」 checkbox is **auto-checked**, and the path box gets the directory's **parent** (its 「当前文件夹」). The relative-path anchor is that parent too (`_selected_base`) → the title shows `./第1集/a.mp4` (not `./a.mp4`) and 「拼接文件夹」 renaming gets the `第1集-` prefix. Dropping several folders, or a folder + files, works too (the path box follows the **first** directory).

**Scan target precedence** — dragging files records them in `_selected_files` (plus `_selected_base`, the **anchor** for the relative paths), and 开始检测 then scans that list instead of the path box. Editing the 文件路径 entry (by typing) clears `_selected_files` via `path_edit.textChanged`, so the next scan follows the path box without needing 清除记录 first; 浏览 and drag use `_set_path` (which sets `_suppress_path_trace`) to write the entry without triggering that. `_scan_target(directory)` returns `('files', list)` or `('dir', directory)`.
- **清除记录 clears `_selected_files` too** (2026-11-04, user requirement): after clearing, 开始检测 must scan **every video in the path box's directory** — *even if the last round was a drag*. So the dragged list is dropped and the scan returns to directory mode. (I briefly had it the other way round — "keep the dragged list" — and the user corrected it.)

**Threading** — `ScanWorker(QObject)` lives in a `QThread` and pushes results back with four signals: `progress(str)`, `result_ready(VideoInfo)`, `finished()`, `cancelled()`. There are two modes because their `base_path` semantics differ:
- directory scan — `base_path = directory` (relative paths anchored to the picked folder)
- drag-dropped files — `base_path = os.path.dirname(files[0])` so the first file shows `./<title>` in the title column

**Parallelism** (2026-11-28) — both heavy paths are now **parallel**. The **detection** path is pure CPU (ffprobe only parses container metadata — it never decodes a frame, so a GPU decoder has nothing to accelerate there); the **snapshot** path can optionally use the GPU (see the "GPU 硬件解码" section below).

- **Detection — parallel ffprobe** (`video_core.run_ffprobe_many`). `ffprobe` accepts **only one input per invocation** (measured: `ffprobe … a.mp4 b.mp4` → `Argument 'b.mp4' provided as input filename, but 'a.mp4' was already specified.`, exit 1; `-i a.mp4 -i b.mp4` probes only the first), so "one process for many files" is impossible — **parallel** is the only lever. Measured on 80 × 1080p files: serial 1.42s → 8-way parallel 0.22s (**6.4×**). A single file costs ~20ms with `user ≈ real` time — it is **CPU-bound, not I/O-bound**, so the core count is the limit.
  - `FFPROBE_PARALLEL = max(2, min(8, cpu_count() - 2))` — two cores are left for the GUI (the main thread is still painting, sorting and decoding PNGs).
  - Threads (not processes) are the right tool: the work sits in `subprocess.run`, which **releases the GIL**, and ffprobe is already a separate process. A process pool would only add spawn cost (and Windows spawn is expensive).
  - `run_ffprobe_many(file_paths, parallel, cancel_event, pause_event, progress, on_result, probe_fn)` returns `[(path, data | None)]` **in input order** (parallel completion order is scrambled); a failed file is present with `data=None`, so "ran and failed" is distinguishable from "never ran". `probe_fn` is the seam: the GUI passes **its own module-level** `run_ffprobe`, because the assertion scripts monkeypatch `video_qt.run_ffprobe` — without that seam every one of those scripts goes red.
  - **Results stream out as they arrive** (`on_result` callback) rather than after the whole batch: waiting for the batch meant a paused scan surfaced **nothing**, and 1000 files sat still until the very end. The GUI buffers by index (`pending` + `next_emit`) so the **table row order stays the scan order** even though completion order is scrambled.
  - **Each round gets its own cancel flag** (`MainWindow._round_cancel`; `self._cancel` is now a **property** proxying to it). The old single shared `self._cancel` broke under parallelism: "paused → cleared records → resume" cancels the old worker, then the new round's `_begin_scan` **cleared** the flag — and the old worker's parallel threads, parked on the pause flag, woke up and kept probing. Two rounds ran at once and their results mixed.
  - **Results probed after the cancel are dropped; results probed before it are kept.** The serial version checked the cancel flag at the top of the per-file loop, so a file already in flight when cancel arrived still contributed (the status bar reported "已完成 1/3"). `run_ffprobe_many` records whether the probe *started* before the cancel and passes that as `on_result`'s 4th argument. Dropping the late ones is what keeps a cancelled round's results out of the **next** round's table (which otherwise corrupts the next round's `continue_scan` decision — it would think those files were already tested and skip them, so a re-scan would test **nothing**).
  - **Pause** is checked **before claiming the next task**, so no new ffprobe starts (the parallel equivalent of the serial "stop between files"). Files already in flight finish.

- **Snapshot extraction — parallel ffmpeg** (`video_qt._snapshot_worker`, `SNAPSHOT_PARALLEL = max(2, min(4, cpu_count() - 2))`). Measured on 24 cells: serial 1.05s → 4-way parallel 0.41s (**2.6×**). Four ways rather than eight: the gain is already saturated by then and the disk starts to thrash.
  - **One task queue, N worker threads.** A cell is claimed atomically from the queue, so no cell is ever extracted twice — that is the "two workers writing the same PNG corrupt it" failure the CLAUDE.md used to record, and it is what the task queue prevents.
  - **Output-path claiming under a lock**: two videos with the same metadata title produce the same file name (the writer uses `os.path.splitext(info.title)[0]`). Serially the second write simply overwrote the first; in parallel both threads would write the same file and **corrupt the PNG**. The worker therefore claims the path **inside a lock** (check + claim are atomic) and falls back to `名_1` / `名_2` suffixes — the same `_1`/`_2` convention the file mover uses.
  - The shared `done` counter is guarded by a `threading.Lock`; the cancel/pause flags are the same `threading.Event` objects as before.

The `self._cancel: threading.Event` is checked before each file is claimed (and before each new ffprobe starts); the status bar then reports "已停止检测（已完成 N/M）" with the counts appended. Cancellation never calls `QThread.terminate()` (on Windows that hangs the whole process). If the thread has not finished when the window closes, it is **orphaned** into `MainWindow._orphan_threads` — a **class attribute** pointing at the same list as the module-level `_ORPHANED_THREADS`, so the registration stays reachable from `__del__` while the interpreter tears down (the class object is referenced by the class itself; CPython ≥ 3.4 does **not** clear module globals at teardown). A dropped reference = a running `QThread` destroyed = `abort`, exit code 134. `main()` waits for those threads inside a `try/finally` and calls `os._exit(0)` in the `finally` — never `flush()` stdout/stderr, because in a windowed build both are `None` and a flush would raise before the `os._exit`. `_on_thread_finished` deliberately **skips `deleteLater()`** for threads already in the orphan registry: a deleted C++ object makes the exit path's `thread.wait()` raise `RuntimeError`, which would skip the `os._exit`.

**Fonts** — `ui_font()` is **lazy** and must be called only after a `QApplication` exists (`QFontMetrics` without a `QGuiApplication` aborts the process with exit code 134). `apply_app_font(app)` is called from `MainWindow.__init__` as well as from `main()`, so anyone constructing `MainWindow()` directly gets the same 10pt font. Two things are **calibrated to 10pt** and must move together if the size ever changes: the main table's row height (`QFontMetrics(ui_font()).height() + 12` → 28px, deliberately not hard-coded) and `video_core.truncate_text`'s fast-path estimate (`per_char = 13` ASCII / `16` CJK — see the comment there; Qt's elide is off, so an estimate that is too small overflows the column). The ASCII constant is the **widest printable ASCII** at 10pt (`W` = 13px), not the average — an average-sized estimate lets wide-glyph text through the fast path unmeasured.

**File mover** — both `_move_passing_files` and `_move_all_files` follow the same shape: confirm via a `QMessageBox` question, `os.makedirs(dest_dir, exist_ok=True)`, then `shutil.move` each file, with `_get_unique_dest` appending `_1`, `_2`, ... on name collisions. `_move_passing_files` filters `video_results` by `is_passing`; `_move_all_files` moves everything regardless of pass/fail. Both are **moves**, not copies, and they walk `video_results` — the **insertion order** list, not the table's sorted order.

**Output directories are created on demand** — scanning/browsing never creates a directory. `snapshot` (screenshots) appears when you click 开始截图 in the dialog; `checked` (moved files) appears when you click 移动达标文件 / 移动全部文件; the poster folder appears when you click 开始下载 in the poster dialog (that dialog's **only** `os.makedirs` call site). The screenshot dialog never calls `os.makedirs` itself — it goes through `MainWindow.ensure_snapshot_dir()`, the single gate for that rule (**查看已有截图 does not create it either** — that button only reads; a missing dir produces a status line). Two fields carry the paths, both derived from the source folder and overwritten on every scan (`_sync_derived_paths`):
- 迁移地址 → `checked_dest_for(parent)` = `<parent>\checked` (backslashes **unconditionally**)
- 截图地址 → `snapshot_dest_for(parent)` = `<parent>\snapshot` (backslashes **only on win32** — deliberate asymmetry, see `docs/产品文档.md` §6 #3)

The 浏览 button picks a **parent** folder and appends the fixed subfolder (`F\snapshot`, `F\checked`); typing a path into the field uses it verbatim.

**Snapshot dialog** — `SnapshotDialog(QDialog)` (modal) with `SnapshotGridModel` + `SnapshotDelegate` + `EnlargeDialog`. The grid is a `QTableView` (rows = files, columns = timestamps) painting `QPixmap` thumbnails via a delegate — not a `QTableWidget` of labels, so the grid area holds no child windows. Only the **320px** thumbnail stays in memory; the 640px original is re-loaded **from disk** by the zoom window. The grid's row height is **`SNAPSHOT_ROW_H` (188px = 180 + 8)** so the 320×180 thumbnail is drawn at its natural size — the delegate scales the pixmap to fit the cell (`KeepAspectRatio`), so a short row crushes it (this was a real bug: Qt's default 30px row rendered it at 53×30). Extraction runs on a **plain daemon thread** (not a `QThread`) so the dialog can be closed mid-run without `abort`; the cancel flag is only checked between cells, so an already-running ffmpeg is not killed.
- **Pause / resume** (2026-11-04): the action button is three-state (`开始截图` → `截图中` → `继续截图`). A second `threading.Event` (`_pause`) pauses the worker **between cells**. On resume, if the timepoint list is **unchanged** the *same* worker is woken up — nothing is re-extracted; if the timepoints **changed**, the current round finishes and a **second round starts automatically** (`_restart_after_done`): the new timepoints are extracted, the already-captured ones are skipped. The skip key is `(row, token)` — **not** the column index, which shifts when timepoints are added/removed. Restarting the worker directly would be wrong: the old worker may still be extracting a cell, and two workers writing the same PNG corrupt it. `_drain_pending()` (before pausing and before resuming) flushes the message queue so "already captured" is judged on an up-to-date model — otherwise the cell that just finished gets extracted a second time.
- **标题列可拖宽** (2026-12-16 用户要求) — the grid's **title** column (section 1) is `QHeaderView.Interactive` (default 300px, min 20px); the 序号 column stays `Fixed` 45px and the timepoint columns stay `Fixed` 328px (= the 320px thumbnail + 8 — a wider column would *shrink* the thumbnail, a narrower one would crop it).
  - ⚠️ **The width lives in the MODEL, not the view** (`SnapshotGridModel._title_width` / `title_width` / `set_title_width()`) — the title text is truncated by the model at that width, and the delegate sets `textElideMode = Qt.ElideNone` (so Qt never elides a second time). The view pushes the user's drag back via `header.sectionResized` → `SnapshotDialog._on_section_resized` → `model.set_title_width()`. Without that round trip, widening the column would still show text truncated at the old width.
  - `_sync_columns()` takes the width from **the model** (not from `SNAPSHOT_TITLE_W`) → rebuilding the columns (点「开始截图」/「查看已有截图」) does **not** reset the dragged width.
  - The width is **not remembered across dialogs** (the dialog is recreated per open) — the user chose 2026-12-16 that it resets to 300.

**GPU 硬件解码** (2026-11-28) — the snapshot extraction can use the GPU. Only the **extraction** path, never the detection path (ffprobe parses container metadata and **decodes no frames** — a GPU decoder has nothing to accelerate there).

- **Backends** (`video_core.HW_BACKENDS`, tried in order): `d3d11va` (primary — Windows-generic, works on NVIDIA/AMD/Intel), `cuda` (NVIDIA), `qsv` (Intel). `detect_hw_backends()` probes the machine and returns the usable ones; it is **win32-only** and **cached** (`@lru_cache`) — probing is a subprocess call, it must not run per file.
- **The bundled Windows ffmpeg is guaranteed to have `d3d11va`** (checked against FFmpeg's own `configure`): it is listed as `--disable-d3d11va … [autodetect]` (on by default) and appears in `HWACCEL_AUTODETECT_LIBRARY_LIST` next to `dxva2` / `cuda` / `nvenc` / `amf`; its only dependencies are `dxva_h ID3D11VideoDecoder ID3D11VideoContext` (Windows SDK headers, provided by mingw-w64) — **no external library**. At runtime it only needs `d3d11.dll`, which ships with Windows. → **There is no need to fetch a different ffmpeg for the GPU feature.** `build.bat` prints the machine's `-hwaccels` output so a stale `ffprobe/` directory is noticed at build time rather than at run time.
- **Detection probes `-hwaccels` ONLY — never `-hwdecoders`** (2026-11-30, the real cause of "the build detects `d3d11va` but the run shows `[CPU]`"). **`-hwdecoders` is not an ffmpeg option at all** — FFmpeg's `fftools/ffmpeg_opt.c` has `hwaccels` (`show_hwaccels`) and **no** `hwdecoders`. So ffmpeg prints `Unrecognized option 'hwdecoders'` and returns a **non-zero** exit code → the probe returned `''` → `detect_hw_backends()` returned an **empty tuple** → the GUI showed `[CPU]` and **the GPU was never attempted**, so there was **no failure to report and no dialog**. That is why the build-time output (`-hwaccels`, a real option) and the runtime behaviour disagreed. `build.bat` and the Windows check script were changed to match.
- **Why `d3d11va` and not `cuda`**: both drive the **same** hardware (the NVDEC engine on an NVIDIA card) — only the entry point differs, and the throughput is set by the hardware, not the entry point. This app extracts a **single frame** and the PNG encode **must happen on the CPU**, so the frame has to be copied back to system memory either way → the two paths differ by **< 10%** (probably not measurable). `d3d11va` also covers every GPU brand, needs **no extra DLL** (`d3d11.dll` ships with Windows), and uses one filter template for all backends.
- **GPU is NOT necessarily faster than the CPU** (2026-11-30, measured by the user on an RTX 3060 + i5-12490F: the GPU path was **slower**). The root cause is **not** a weak GPU — **hardware decoders cannot skip frames**:
  - ffmpeg's h264 **software** decoder supports `skip_frame` → with an input seek it decodes up to the keyframe and then **throws the frames in between away without decoding them**.
  - A **hardware** decoder has **no such ability** → the whole GOP has to be **really decoded**.

  Measured (4K, macOS videotoolbox standing in for D3D11VA, target 20 s in):

  | GOP length | CPU | GPU |
  |---|---|---|
  | 25 frames | 0.07 s | 0.14 s |
  | 750 frames | 0.27 s | **3.72 s** |

  → **The GPU's cost is proportional to the GOP length**; the CPU barely cares. So **only short-GOP files are worth sending to the GPU**.
  - **"GPU decode + CPU locate" is NOT possible**: ffmpeg has **one** decoder per stream — it cannot decode half on the CPU and half on the GPU. If the GPU decodes, it must decode the whole GOP, which *is* the slowness. (Measured alternatives: `-skip_frame nokey` on the GPU path drops it to 0.11 s but **changes the semantics** — you get the keyframe, not the requested frame.)
  - → **Never assume the GPU wins — measure it.** `video_core.benchmark_extract_strategies(path, seconds)` runs **both** strategies once and reports which is faster. The worker calls it **once per file** (all timepoints of a file behave alike) and puts the file on the CPU path when the GPU is not worthwhile (a 10 % margin is required, so noise does not cause needless switching). The benchmark writes to a **temp file**, so it cannot leave a half-written PNG behind.
  - **The benchmark measures the LATEST timepoint of the file** (it accepts a list and uses `max`): the GPU's cost grows monotonically with the target position, so measuring an early timepoint would **underestimate** it and wrongly conclude "the GPU pays off".
- **Two ffmpeg traps, both measured (2026-11-28)**:
  - **`-hwaccel_output_format` must be given explicitly.** Without it ffmpeg **silently falls back to software decode** — no error, but no GPU either. Every backend therefore sets it.
  - **`hwaccel` and the filter chain must be paired.** `scale_cuda` only accepts cuda frames, `scale` only accepts software frames; mixing them fails with *"Impossible to convert between the formats"*. The `cuda` backend therefore has its own template (`scale_cuda=… ,hwdownload,format=nv12`) and the others share `hwdownload,format=nv12,scale=…`.
- **The GPU path uses an **output** seek; the CPU path keeps an **input** seek** (2026-11-30, after the user reported "the build detects `d3d11va` but the run shows `[CPU]`").
  - **Input seek** (`-ss` **before** `-i`) makes ffmpeg *jump* to the timestamp: it decodes from the previous keyframe and throws the frames away → the hardware decoder has to **reset repeatedly** during the seek, which fails easily on D3D11VA; the extracted frame may also be from *before* the target time.
  - **Output seek** (`-ss` **after** `-i`) decodes normally and grabs the frame at the time → the hardware decoder runs smoothly and the frame is exactly the requested one.
  - The CPU path keeps the input seek — it works fine there and is much faster (no decoding from 0). Each path takes what suits it.
  - ⚠️ Note this is **not** the reason the GPU is slower (that is the frame-skipping ability, see above) — it is the reason the GPU path **works at all**.
- **Failures are no longer swallowed** (2026-11-30). `video_core.LAST_EXTRACT_ERROR` holds the last failure (command + ffmpeg's stderr) and `video_core.LAST_GPU_ERROR` holds the **GPU** failure specifically — the CPU retry overwrites `LAST_EXTRACT_ERROR`, so without a separate global the actual reason to investigate is lost. When the GPU gets switched off, the dialog pops up a **「GPU 加速未生效」** box with the details (copyable).
- **Per-file CPU fallback is mandatory.** Some files cannot be hardware-decoded at all (e.g. 444p) — the GPU path then **fails outright with no output** (it does not merely get slower). `video_core.extract_frame(path, seconds, out, backend=…)` tries the GPU path and, on failure, retries on the CPU.
- **`extract_frame` stays backward compatible**: `backend` is an optional keyword; the existing three-argument call is unchanged. The worker calls it **without** the `backend` keyword on the CPU path — the assertion scripts replace `video_qt.extract_frame` with three-argument fakes, and an extra `backend=None` would raise `TypeError` and silently extract **nothing**.
- **Consecutive GPU failures turn the GPU off** (`_GPU_FAIL_THRESHOLD = 3`): if the GPU path fails three times in a row, the rest of the round goes to the CPU — otherwise every remaining file pays a ~90 ms failed attempt. The worker reports the backend actually used back to the GUI via a `('backend', …)` message.
- **Parallel width depends on the backend**: `SNAPSHOT_PARALLEL` (CPU, up to 4) vs `SNAPSHOT_PARALLEL_GPU` (**2**, user decision) — GPU decoder instances are limited (NVDEC sessions) and the bottleneck has moved off the CPU.
- **UI**: a 「使用 GPU」 checkbox on the snapshot dialog's top row (**unchecked by default** — changed 2026-12-05, the user asked; the hardware decoder is **not always faster**, so the CPU path is the safe default; the label was 「使用 GPU 加速」 until 2026-11-30 — 「加速」 was dropped because the GPU is not always faster, see above). The status line shows `[GPU]` or `[CPU]` so the user can see which path actually ran.

> ⚠️ **The GPU path is NOT verified on macOS.** This machine's ffmpeg lists only `videotoolbox` / `vulkan` in `-hwaccels` — **no `d3d11va`** (that is a Windows backend) — so the GPU path always fails here and falls back to the CPU. What the assertion script covers on macOS is the *logic* (probing, backend table, argument assembly, **fallback**, checkbox, parallel width, consecutive-failure switch-off). **Real GPU execution, pixel-for-pixel equality with the CPU path, and the actual speed-up must be verified on Windows** — see the checklist below.

**Windows 实机验证清单** (cannot be done on macOS):
1. `ffmpeg -hide_banner -hwaccels` lists `d3d11va` (that is the **only** probe — there is no `-hwdecoders` option in FFmpeg)
2. A 1080p H.264 file extracts a frame via the GPU path and the PNG **matches the CPU path pixel-for-pixel**
3. **Which one is actually faster?** Run the check script — it prints both timings. ⚠️ **Do NOT expect the GPU to win**: a hardware decoder **cannot skip frames**, so its cost scales with the **GOP length** — long-GOP files are much slower on the GPU. Only short-GOP files benefit.
4. A 444p file (no hardware decode) falls back to the CPU and still produces an image
5. The status line shows `[GPU]` / `[CPU]` — and with the benchmark in place, files where the GPU does not pay off are **put on the CPU automatically**


**Timepoint rows** (2026-11-04) — each timepoint is a **group**: `[QLineEdit][× delete]`, and a **reverse** one also carries a bold **`R`** label in front (forward ones carry **no** label). The kind is **正** (from the start) or **逆** (from the end: the actual capture moment is `duration_seconds - entered`, so it is computed **per video**). The kind is chosen **when adding** — the `+` button carries a menu (正时间点 / 逆时间点). The three defaults are 正 / 正 / **逆** (the third one, `00:01:00:00`, is a minute from the end). A reverse timepoint is stored with an **`R` marker** (`R00:01:00:00`) — that is what ends up in the file name (`…_t3_R00-01-00-00.png`), so the type survives and 正/逆 with the same number never collide. The grid header renders it as `T3: R00-01-00-00` — **the same shape as the file name**. **Every timepoint can be deleted, including the defaults** (this replaced the old "no delete button" rule — the user asked for it).

**Timepoint drag-reorder** (2026-12-05, user request) — the timepoint
groups can be **dragged into a different order**.
- **Each group is now a `TimePointRow` container** (`[≡ handle][R][edit][×]`).
  The three widgets used to be laid out **flat** in `self._tp_layout` — with
  no "group" object there was **nothing to drag**. `TimePointGroup` keeps
  the old fields (`kind` / `label` / `edit` / `delete_btn`) **and** points at
  its `row`; the assertion scripts still use `first_widget()` / `edit` /
  `delete_btn` unchanged.
- **The handle is a separate widget** (`_DragHandle`), not the whole group:
  pressing inside the `QLineEdit` means **select text** and pressing the
  `×` means **delete** — neither can double as a drag. The grip is
  **painted** (three small bars), not a text glyph: a symbol like `≡` is
  missing from some Windows fonts (宋体), a drawn grip is identical
  everywhere.
- **Drag payload**: `QMimeData` with `_TIMEPOINT_MIME` =
  `application/x-vdcheck-timepoint` carrying the **group index**. The drop
  side is the pointer's position over the target row: **left half = insert
  before**, **right half = insert after** (a blue bar marks it).
- ⚠️ **`QLayout` geometry is updated on the next event-loop pass**, not by
  `insertWidget` itself → `move_time_point` calls
  `self._tp_layout.activate()` so the swap is visible immediately.
- **The grid's columns follow the new order** — but the **thumbnails stay
  with their own timepoint** (`SnapshotGridModel.reorder_time_columns` +
  `SnapshotDelegate.reorder_columns` remap `(row, col)` → `(row, new col)`).
  The mapping is by **group id** (`TimePointGroup.gid`), not by token
  value: two timepoints can carry the **same** value, and then a token
  lookup is ambiguous.
- ⚠️ **While a round is in flight (`running` / `paused`) the grid's columns
  are NOT reordered** — the worker's column index comes from
  `enumerate(tokens)` **at launch time**, so moving a column mid-round
  would paste the extracted frames into the wrong cells. The inputs may
  still be reordered (the next round picks the new order up).
- The **drag handle is disabled while extracting** (`_set_time_points_enabled`).
- 「查看已有截图」's columns come from the **directory**, not from the input
  boxes → `_tp_col_gids` is empty there and a drag does **not** touch them.

**Three snapshot buttons** — the dialog's top row carries 查看已有截图 / 清除截图 / 开始截图, and they are deliberately **different jobs**:
- **开始截图** extracts frames and **overwrites** the files on disk. Unchanged since 2026-10-27.
- **查看已有截图** (`_on_view_existing`) is **read-only**: it scans the snapshot dir for filenames matching the writer's rule, matches them against the current selection, and back-fills the grid. It never extracts, never writes, and **never creates the directory** (a missing dir only produces a status line). The **timepoint columns come from the directory** (whatever timepoints exist on disk, sorted), *not* from the input boxes — the input boxes belong to 开始截图 and are left untouched.
- The scan + decode runs in a **background thread** (`_existing_worker`, mirroring `_snapshot_worker`): the worker parses filenames, then decodes each PNG into a **QImage** (reentrant → safe off the GUI thread) and hands it to the main thread, which builds the **QPixmap** (`QPixmap` may only be created on the GUI thread). The queue is **bounded (maxsize=20)** so a slow main thread applies back-pressure instead of letting decoded images pile up in RAM. The bottom status line reports `分析中 N/M 个文件` → `加载中 K/T (视频名)` → `已有截图: …`; both buttons are disabled while it runs.
- The match key is `os.path.splitext(info.title)[0]` — the *same* string the writer uses (`VideoInfo.title` is the ffprobe metadata title, falling back to the filename stem), so the two sides agree by construction.
- A cell with no match gets `CellState(status='empty')` → the delegate paints **nothing**. `'empty'` is distinct from `'idle'` ('…', "not extracted yet") — that distinction is the point of the feature.
- Same (video, timepoint) twice on disk → the newer mtime wins.

**清除截图** (2026-11-13) — the third button, between 查看已有截图 and 开始截图. It wipes the **displayed** screenshots **and deletes their files**:
- **Scope = what is on screen.** The delete list is built per cell (`_collect_shown_snapshots` → each `'done'` cell's `image_path`), then deduped by `video_core.unique_snapshot_paths` (abspath + `normcase` — two videos with the same metadata title write the **same** file name, so two cells can point at one file; deleting it twice would raise `FileNotFoundError`). Files in the snapshot dir that are **not displayed** (other videos, other timepoints, non-conforming names) are left alone — invisible things are not touched.
- **Enablement** = "the grid actually shows a screenshot" (`_update_clear_btn`): covers 完成 / 暂停 / 中途取消 (state back to `idle`, pixels still on screen) / 「查看已有截图」加载完. Disabled while `state == 'running'` or `_loading_existing` (the worker is writing files / images are being pasted in). It greys itself out after a clear.
- **Confirmation** — `QMessageBox.question` (default 否) listing the file count and the snapshot dir; when paused, an extra 「暂停中的抽帧将结束。」 line.
- **While paused, clearing ends the round**: the extract worker is a **forward-only** loop, so cells it already passed cannot be re-extracted — ending it is the only predictable outcome. `_cancel` + `_pause` are set, the worker exits, `_on_snap_done(cancelled=True)` puts the state back to `idle` and the button back to 「开始截图」. The status line then says 「已清除 …」, not 「抽帧已取消」 (`_clear_msg`).
- **The late cell race**: the worker may be *mid-extraction* when the pause lands, so its file is written after the clear. `_mark_done` therefore checks the `_cleared` flag — such a file is **deleted on arrival** and never pasted into the grid (otherwise a screenshot would reappear right after being cleared).
- Cleared cells go back to **`'idle'`** (grey 「…」); **failed cells (red ×) and `'empty'` cells are left alone** — they are not screenshots. The progress bar resets to 0.

**人物海报** (2026-12-02) — the snapshot dialog's **second mode**. It picks
frames that **contain the main character, look clean, and are pleasant** — 1~3 per
video, **original resolution**.

> 📖 **功能逻辑的技术说明**（流水线全图、每个判据的数字、实测数据、代码地图）
> 在 [`docs/人物海报.md`](docs/人物海报.md)。下面记的是**取舍与坑**。
>
> ⚠️ **优化中**（2026-12-05 起）—— 审查文档 [`docs/人物海报方案审查与优化建议.docx`](docs/人物海报方案审查与优化建议.docx)
> 逐条核对后定了三份文档：[`人物海报优化方案.md`](docs/人物海报优化方案.md)（核对 + 取舍）·
> [`人物海报优化spec.md`](docs/人物海报优化spec.md)（实现规格）·
> [`人物海报优化实施计划.md`](docs/人物海报优化实施计划.md)（任务分解）。
> **Phase 1（判据大改）/ 2（两阶段采样）/ 3 的黑边 + 源素材规格 已落地**
> （见下）；**2026-12-06 又做了一次整体梳理**，修了三个真 bug 并把三份
> 文档跟代码对齐。剩下的：人工标注（Top-N 命中率）/ Windows 实机 / GPU 基准。

- **Entry is INSIDE the snapshot dialog**, not the main window. The user's flow is
  「检测 → 进弹窗 → 出图」→ the file list is the **same** `video_results`, so
  switching modes needs no re-selection, and the two modes can be toggled back
  and forth. The main window has **zero** new buttons.
  - `PosterPanel` lives in a `QStackedWidget` next to the snapshot grid. The
    「人物海报」button toggles: title → 「人物海报」, grid → poster panel, the
    timepoint row hides, 「开始截图」→ 「开始精选」.
  - ⚠️ The panel must receive the **dialog explicitly** — `self.parent()` is the
    `QStackedWidget`, and `parent.parent()` is `None` at construction time (the
    panel is not `addWidget`-ed yet).
  - ⚠️ `QHBoxLayout` has **no** `setVisible` → the timepoint row needs a
    `QWidget` container to be hidden.
- **Algorithm — coarse filter + fine stage** (`video_poster.analyze_video`):
  1. **Coarse filter** (every sampled frame, no tracking): ffmpeg `-vf fps=N`
     sampling (**drops frames during decode**) → YuNet face detection → quality
     metrics → **shot grouping**.
  1b. **Fine stage** (2026-12-05, Phase 2): for each of the top
     `FINE_CANDIDATES` (12) coarse candidates, re-sample its **±1 s
     neighbourhood at 8 fps** (original resolution) → re-run the criteria →
     take the best frame in the window.
     - ⚠️ **WHY**: the coarse pass sees only 1 frame/s, but **subtitles are
       intermittent** (2–3 s per line) and **a blink lasts 100–400 ms** →
       the clean gaps are simply invisible at 1 fps. Measured: an 8 fps
       window contains **6–16× more** subtitle-free frames.
     - ⚠️ **The exclusions (subtitle / closed eyes) happen HERE, not in the
       coarse pass**: excluding at 1 fps cuts the candidate pool from
       41/44/25 frames down to **8/8/8** (measured).
     - ✅ **The poster IS the scored frame**: the fine frame is kept as JPEG
       bytes (`FrameScore.jpeg`) and written straight to disk — no re-seek
       by timestamp (which could land on a different frame).
     - ⚠️ The window must be decoded at **original resolution** — the
       openness judgement disagrees with the 960-wide thumbnail on 2 of 9
       frames.
     - Cost: **6.3 s → 10.8 s** per 145 s 1080p clip.
  2. **Tracking** (over **every** frame that has a face): track along the
     timeline → accumulate each track's **on-screen duration** → the longest
     one is the **main character**.
  3. **Select**: duration weight + composition/quality score → sort → dedup →
     top N.
  - ⚠️ **The order of stages 2/3 was changed on 2026-12-05**: it used to cut
    the top **50** by the score *without* the duration bonus and then build
    the tracks from **those 50 only** → the 「who is on screen longest」
    statistic only existed inside those 50 frames, so a character who is on
    screen the whole time but scores poorly on composition/quality could
    **never** be picked. Now the tracks are built over **all** frames with a
    face, the duration bonus is applied, and only then is the top-N cut made.
    `video_poster.duration_norm()` is the shared helper (0~1, **renamed**
    from `duration_weights` which returned a 1.0~1.5 multiplier).
  - Scoring weights (2026-12-05): 主体性 0.30 / 清晰度 0.20 / 构图 0.15 /
    亮度 0.10 / 对比度 0.05 / **干净度 0.20**, **plus** the duration bonus
    (up to **+0.12**, additive).
  - ⚠️ **The score no longer clamps at 1.0** (2026-12-05) — it used to, and
    the weight sum is *exactly* 1.00, so the clamp ate **both** the duration
    bonus (it only worked below raw 0.667 → the better the frame, the less
    the bonus mattered) **and** the subtitle penalty (on a maxed-out frame
    the penalty was compressed to **0** → a subtitled frame tied with a
    clean one). Measured: **4 of 9** output frames scored exactly 1.000 →
    the ranking was effectively dead. Now: additive bonus, additive
    penalty, **only the lower bound is clamped**.
  - **主体性 = 景别项 × 0.7 + 脸数项 × 0.3** (`subject_score`) — **the
    criterion changed on 2026-12-05 from 「脸框面积占比」 to 「景别」
    (face height / frame height)**.
    - ⚠️ **Why**: the subject box **is** the face box (`max(faces, key=area)`),
      and a face box covers at most **42 %** of a 16:9 frame → the old
      「面积上限 50 %」 was **unreachable** (the earlier 「75 % → 50 %」
      change was a **no-op** for landscape material), while the *lower*
      bound (3 % = a face 26.7 % of the frame height) **killed every
      full-body / medium shot**. Measured: a full-body shot scored **0.33**
      and a 怼脸 **1.00** — the exact opposite of 「别选怼脸」.
    - Now (`shot_score`): face height ≤ **0.08** → 0.80 (远景/全身 is a
      **legal** poster), **0.08–0.36 → 1.00** (the sweet spot),
      > 0.36 → smooth drop to **0.20**, face filling the frame → **0.05**.
    - ⚠️ **「我不需要特写海报」** (user, 2026-12-05) → the close-up band is
      punished **hard** (0.20 / 0.05, not a mild discount). 65 % of the
      faces in the test material are close-ups → a mild penalty loses.
    - ✅ Both ends are **smooth** (smoothstep, zero slope at every seam).
    - The face-count part: **1~2 faces → 1.0**, from 3 faces on it drops
      by 0.25 per extra face → **group scenes are effectively excluded**.
  - ⚠️ **「画面干净」was never actually implemented** (2026-12-05) —
    `clutter_score` divided the edge density by **30**, but the measured
    density is **0.000–0.084** (two orders of magnitude off) → the score
    was always 0.997–1.000 and **never discriminated**. Now the limit is
    **0.05** (measured 95th percentile 0.063) and the weight went
    0.10 → **0.20**: a frame with a burned-in system-prompt box drops from
    0.997 to **0.00**.
  - ⚠️ **The scene-cut filter is gone** (2026-12-05) — it *dropped* every
    frame whose correlation with the previous sample was < 0.7, i.e. the
    **first frame of every shot** (which at 1 fps is often the good one).
    Now: `build_shots()` only **groups** the frames into shots, and a cut
    costs `TRANSITION_PENALTY` instead of the frame.
    - ⚠️ **The grouping must run on the WHOLE sampled sequence**, not on the
      candidate pool: candidates are sparse, so the cut points *between*
      them are missing → the whole clip becomes one shot → 「one poster per
      shot」 leaves **1 poster per video** (measured).
    - ⚠️ **Diversity is applied at the pool level** (`diversify_by_shot`):
      one frame per shot. Doing it later (in `select_best`) lets the top-50
      be monopolised by one long scene → again only 1 poster.
  - ⚠️ **侧脸 is penalised** (`profile_score`, 2026-12-05) — a profile
    shot is not a poster: you cannot tell who it is and the features
    distort. Two signals from YuNet's 5 landmarks, the worse one wins:
    **eye distance / face width** (frontal 0.33–0.50, profile ≈ 0.15) and
    **nose-to-mouth / eye distance** (frontal ≤ 1.09, profile ≈ 2.38).
    Measured on 19 real frames the user graded by hand: both profiles
    caught, **zero false positives** on the other 17.
  - ⚠️ **Across shots, only the time interval is checked** (`_too_close`) —
    the geometric test (subject position + area) wrongly rejects the same
    face in a different shot (measured: 6 of 8 candidates were the same face
    in different shots).
  - 「画面干净」 = 背景不杂乱 (Canny edge density **outside** the subject box)
    + 没有转场模糊 (scene-cut detection **and** low Laplacian variance).
  - 「人物在画面中央」 = distance from the subject-box centre to the golden
    section point (portrait videos use 0.5 / 0.42).
  - **Track merging** (user decision): gap < 5 s **and** horizontal distance
    < 25 % of the width **and** area ratio 0.5~2.0 → same person. Without the
    5 s rule, a character who leaves for 10 s counts as two people and the
    「longest on screen」 statistic is worthless.
    - ⚠️ Since the tracks now cover **all** frames (not 50), `merge_tracks`
      prunes the tracks that are **too old to merge with** (the gap rule
      already excludes them) — O(n²) → O(n × the recent few). The merge
      *result* is unchanged (the first match in insertion order still wins).
- **「停止」works during the analysis** (2026-12-05) — `analyze_video` takes a
  `cancel_event` and checks it every 32 frames (~0.1 s at 4K) →
  raises `AnalysisCancelled`. The worker treats that as **"cancelled", not
  "failed"** → no 「没有找到合适的人物画面」 box, and the progress counter
  does not count it. Before this, 停止 only took effect *between* videos, so
  a 1-hour video had to be analysed to the end.
- **Hard subtitles are detected and avoided** (2026-12-05, user request) —
  a poster with burned-in subtitles is ugly. `subtitle_score()` returns a
  **continuous** 0~1 "looks like a row of subtitles" score:
  - Only **two bands** are looked at: the bottom 40 % and the top 26 %
    (`SUBTITLE_BANDS`). The middle is skipped — subtitles are never
    there, and that is where the person is (the cost of a false
    positive is highest).
  - **Adaptive threshold** (not global Otsu — a bright scene would make
    the whole frame "text") → connected components → keep the
    character-shaped ones (height 9 px…10 % of the frame, solid enough,
    not a long bar) → group them into **rows** → score each row by
    count × coverage × height-consistency × gap-tightness × span.
  - ⚠️ **Continuous score, NOT a boolean.** Measured on 12 real clean
    frames + 60 synthetic subtitle frames: the binary decision is too
    unreliable (at 0.5: 1/12 clean frames misjudged, 19/60 subtitle
    frames missed) but the **ranking is good (AUC 0.944)**. So:
    - `frame_score()` subtracts `SUBTITLE_PENALTY × fs.subtitle`
      (**additive** — a multiplicative penalty would be eaten by the
      final `clamp`, the same trap as the duration bonus).
    - The 「排除字幕」 checkbox (default **on**) additionally drops the
      frames above `SUBTITLE_EXCLUDE_LIMIT` from the candidate pool.
      ⚠️ **The fallback changed on 2026-12-05**: it used to fall back to
      **everything**, which produces **subtitled posters** — and 「无字幕」
      is a hard requirement. Now it falls back to the **least-bad** batch
      (subtitle score within `SUBTITLE_FALLBACK_MARGIN` of the lowest) and
      marks them `subtitle_suspect` → the preview shows a
      **「可能含字幕」 badge**.
    - ⚠️ **Measured**: on real drama footage the exclusion cuts the
      candidate pool from 41/44/25 frames down to **8/8/8** → the fallback
      is common, so the badge matters. And a 1 fps sample **cannot see** the
      gaps between subtitles — re-sampling the candidate's neighbourhood at
      8 fps finds **6–16× more** subtitle-free frames (Phase 2).
  - Cost: **~2.0 ms/frame** at 4K (measured), and only on frames that
    **have a face** → ~+4 % on a 10-minute 4K video.
  - ⚠️ **Soft subtitles need nothing** — an external `.srt` or an
    embedded subtitle track is not in the picture, so it never appears
    on the poster.
  - ⚠️ MSER (OpenCV's built-in text detector) was tried and rejected:
    11.75 ms/frame (6× slower) and it did not match the filters.
- **Closed eyes are rejected** (2026-12-05, user request) — a poster with
  the subject's eyes shut looks like they are asleep.
  - ⚠️ **The judgement is now on the SUBJECT's face** (2026-12-05), not
    「all faces in the frame」: the old `all(...)` rule let a frame through
    where the **lead had their eyes shut but a bystander didn't**.
    `subject_eyes_closed()` judges the biggest face.
  - ⚠️ **Normalised per person** (`apply_eye_normalization`): a person with
    naturally narrow eyes may only reach 0.02–0.03 → the fixed 0.04
    threshold would reject them **every single time**. The limit is now
    `min(absolute, 0.35 × that person's own 90th percentile)`; tracks with
    fewer than 10 samples use the absolute threshold only.
  - **YuNet gives 5 landmarks** (right eye / left eye / nose / two mouth
    corners) — they used to be **thrown away**; they are now kept on
    `Face.landmarks` (in **original** coordinates). Measured accuracy:
    ~10 px on a 190 px face.
    - ⚠️ YuNet's "right eye" is the **subject's** right = the **viewer's
      left**. Do not hard-code which index is which.
  - `eye_openness()` crops the eye region from the **original** frame
    (the detection runs on a 320 px thumbnail — the eyes are a few pixels
    there), finds the **dark blob nearest the landmark**, and returns
    `blob height / face height`.
    - An open eye has a **tall** dark iris; a closed one only a thin
      horizontal lash line.
    - The eyebrow does not interfere (the blob must be within ±35 %
      horizontally and ±60 % vertically of the landmark) — measured.
    - ⚠️ **The MAD needs a floor** (`max(4.0, …)`) — otherwise a uniform
      patch makes the threshold sit on the median and half the crop
      becomes "dark".
    - The result is **scale free** (the denominator is the face height):
      measured 0.049~0.094 for open eyes and 0.007~0.033 for closed
      ones, unchanged when the same face was shrunk to 85 px.
  - `EYE_CLOSED_THRESHOLD = 0.04` sits in the middle of that gap.
    ⚠️ It was calibrated on **one** piece of real footage (an outdoor
    video, 3 big faces) — it is a named constant, adjust it if the
    user's material behaves differently.
  - **Both eyes must be closed** for a face to count; a frame counts only
    if **every** face is closed. Undecidable cases (no landmarks, face
    too small, profile/occluded → the openness reads `None`) are treated
    as **open** → never rejected.
  - The exclusion happens **after** the tracks and the duration bonus →
    the 「who is on screen the longest」 statistic is unaffected. Like the
    subtitle exclusion it **falls back to everything** if that would empty
    the pool (otherwise a video of a sleeping person would produce
    「没有找到合适的人物画面」).
  - Cost: ~0.2 ms per face (two small crops) → ~+30 ms on a 10-minute
    video.
- **Posters are JPEG, not PNG** (2026-12-05, user request) — `poster_filename`
  returns `{name}_best{N}.jpg` and `extract_frame_at` encodes with
  `-c:v mjpeg -q:v 2` (qscale 2~31, 2 = best). The **same pixels**, a much
  smaller file. ⚠️ The extension and the codec must agree — ffmpeg picks
  the muxer from the extension, so `.jpg` + `png` codec = a broken file.
- **The poster run must start the poll timer itself** (2026-12-05, user
  report: 「实际已经出完图，状态还停在『正在分析…0%』」) — `_poll_timer`
  belongs to the **dialog**, and the snapshot path (`_start_snap`) plus
  「查看已有截图」 (`_on_view_existing`) were the only ones that started
  it. `PosterPanel.start()` now starts it too. Without it the worker's
  messages are **never consumed**: the images are produced (the worker
  thread runs on its own) but the status line stays at 「正在分析…」 and
  the preview slots stay empty — and the *second* run is just as stuck
  (the timer had already been stopped by the first snapshot run).
  - ⚠️ The three background paths **share** that one timer → whoever
    finishes must not stop it if another path is still running →
    `SnapshotDialog._stop_poll_if_idle()` (checks the snapshot state, the
    existing-snapshot load **and** the poster panel's state).
  - ⚠️ Call it **after** the state has been updated — `_on_snap_done` used
    to call it while `self._state` was still `'running'` → the timer
    never stopped.
- **The status line names the video and the stage** (2026-12-05) — the worker
  emits a **`best_stage`** message at each stage: `分析` (decode + face
  detect + score — the slow one) / `选片` (dedup + rank) / `出图` (write the
  full-resolution PNGs). The status line becomes
  `正在精选 {done}/{total} ({video} · {stage})`.
  - ⚠️ The videos run **in parallel** → the status line can only show the
    **most recent** one. That's why **each row shows its own stage** too
    (`PosterPanel._set_row_stage` writes 「分析中…」 into the row's first
    empty slot).
  - ⚠️ `QLabel.setPixmap()` **clears the text** (Qt calls `clearContents`)
    → the placeholder must be set **pixmap first, text second**, or the
    `…` never shows and the slot is blank. Same in `start()`.
  - The 「正在停止…」 line is **held** by a `_poster_stopping` flag — the
    stage messages that arrive after 停止 must not make the line flicker.
- **Poster file names are sanitised** (2026-12-05) — the name comes from
  ffprobe metadata / the file name and is **free text**: `AC/DC` would add a
  directory level to the output path (unwritable) and `12:34` is illegal on
  Windows. `video_core.safe_base_name()` replaces the Windows-illegal
  characters with `_`, collapses whitespace, strips leading/trailing dots,
  truncates to 120 chars and **escapes the Windows reserved names**
  (`CON` / `NUL` / `COM1`… — those cannot be written at all, not even
  `CON.txt`).
  - ⚠️ **`_best{N}` → `_p{N}`** (2026-12-05): it is 「the Nth one」, not
    「the best one」.
  - ⚠️ **The base name is the FILE-NAME stem, not the metadata title**
    (2026-12-05): series metadata titles are often the same for every
    episode → two episodes collide → the second file becomes
    `剧名_p1_1.jpg` (episode number and poster index mixed together).
- **Portrait (竖屏) is handled in four places** (2026-12-05) — everything
  below used to assume a landscape frame:
  1. **Composition centre** — `analyze_video` now derives `portrait =
     (frame_h > frame_w)` from the first decoded frame and passes it to
     **every** `frame_score` call, so the vertical golden point is
     `(0.5, 0.42)` instead of `(0.5, 0.45)`. This matters more than it
     looks: since the candidate-pool rework (2026-12-05) that score
     decides **which frames are picked at all**.
  2. **Poster preview** — `scaledToWidth(320)` on a 1080×1920 poster gives
     320×**569**, which a 180 px-tall label **clips** (only the middle
     third was visible). Now scaled with `KeepAspectRatio` → 101×180, the
     whole poster fits.
  3. **Enlarge dialog** — 人物海报 enlarges the **original-resolution**
     image (4K = 3840×2160); putting that into a `QLabel` made the dialog
     bigger than the screen. `EnlargeDialog._fit_size()` now scales it to
     fit (no-op for the 640 px snapshots).
  4. **Snapshot thumbnail cache** — the same `scaledToWidth` pattern made
     every portrait cell hold 320×569 instead of 101×180 (**10× the
     memory**). The delegate already scaled to fit when painting, so the
     display is unchanged.
- **Black bars (letterbox) are detected and excluded from the metrics**
  (2026-12-05, Phase 3) — `detect_content_rect()` runs ffmpeg's
  `cropdetect` once per video (measured **0.15–0.47 s**). Measured on real
  movie sources: **138 px top and bottom = 26 % of the frame height**.
  ⚠️ Without it, **four criteria are biased**: brightness (the bars are
  black → the mean is pulled down), the background edge density (no edges
  in the bars → the density is diluted → cleanliness is inflated), the
  **shot size** (the denominator is the whole frame → the face looks 26 %
  smaller than it is) and the composition centre.
  - ⚠️ **`cropdetect=24:2:0`, not the default `round=16`** — cropdetect
    rounds the detected size to a multiple of `round`; with 16 a **360-tall
    video without bars** is reported as 352 → a pointless 8 px crop.
  - The **output** keeps the bars by default (a UI switch 「裁掉黑边」) —
    cropping changes the aspect ratio (16:9 → 2.4:1).
- **Source specs are probed** (2026-12-05, Phase 3) — `probe_video_meta()`
  reads the container's `start_time`, the pixel aspect ratio, whether the
  source is **interlaced** and whether it is **HDR**; the ffmpeg filter
  chain is assembled from that (`yadif` for interlaced, `scale=iw*sar` +
  `setsar=1` for anamorphic, tone-mapping for HDR).
  - ⚠️ The HDR tone-map needs `zscale` (libzimg) which the **bundled
    ffmpeg may not have** → the filter list is probed once and the chain
    falls back to the built-in `tonemap`, and to nothing at all if that is
    missing too (a washed-out picture, but **never a crash**).
  - ✅ **`start_time != 0` does NOT break the frame alignment** (measured):
    ffmpeg's `-ss` (input option) and the `fps` filter both count from the
    **start of the file**, so the sampled frame and the frame re-seeked by
    timestamp are the same one. Asserted in the source-spec script.
- **The composition got two extra checks** (2026-12-06) — a face **cut off
  by the frame edge** (≤ 1 % of the frame → up to −0.15) and **too much
  headroom** above the face (> 12 % of the frame height → up to −0.05).
  Both are measured against the **effective picture area** (black bars
  removed), so they are resolution- and letterbox-independent.
- **Neighbourhood stability** in the fine stage (2026-12-06) — a frame that
  differs from **both** of its neighbours is a dissolve → up to −0.10. The
  `min` of the two differences is what matters (at a cut, the new shot's
  first frame differs from only **one** neighbour) and the window's end
  frames are skipped (only one neighbour → not enough evidence).
- ⚠️ **The sharpness and cleanliness terms cancel each other** (measured
  over 1054 real frames): the background edge density correlates **0.84**
  with the whole-frame Laplacian, so a busy background *raises* the
  sharpness score while *lowering* the cleanliness score — the two terms
  correlate **−0.78**, and their sum discriminates *less* (σ 0.046) than
  either alone (0.073 / 0.048).
  - ⚠️ **The obvious fix does NOT work**: computing the sharpness on the
    **subject region** only moves the correlation to 0.715 / −0.734 (the
    background being busy usually means the scene is busy). It also does
    not help the soft 竖屏 material (whole-frame 45–62 vs subject 41–47 —
    the *face* is soft too; that material is an AI-generated short video
    with a beauty filter). **Deliberately not done** — it would require
    re-calibrating the `/300` threshold for no measured gain.
- **Quality metrics run on a 960-wide thumbnail** (2026-12-05) —
  `video_poster.METRIC_WIDTH = 960`. They used to run at the **native
  resolution** (Laplacian + Canny over 8.3 Mpx on 4K = **18.6 ms/frame**, 57 %
  of the whole pipeline).
  - The four metrics are per-pixel statistics → identical ranking on a
    thumbnail, **16× cheaper**.
  - It also fixes a latent bias: Laplacian variance **varies with the
    resolution** (same content, natively rendered: 720p 420 / 1080p 342 /
    4K 294) → the old `/300` full-marks line was systematically harsh on 4K.
    At 960 wide all three land at **~290** → the **thresholds did not need
    to change**.
  - ⚠️ The **subject box must be scaled** into the thumbnail's coordinate
    system (`sx = METRIC_WIDTH / width`) — otherwise 「背景边缘密度」 measures
    the whole frame instead of the background.
- **The dedup is resolution-independent too** (2026-12-05) — `frames_similar`
  compared the subject's centre in **raw pixels** against a fixed 40 px,
  which means different things at different resolutions:
  | resolution | 40 px is … of the frame width |
  |---|---|
  | 720p | 3.1 % |
  | 1080p | 2.1 % |
  | 4K | **1.0 %** |
  → the same shot was judged "different" on 4K but "the same" on 720p, so
  「最多 N 张」 was easier to fill on 4K.
  - Now both centres are converted to the **960-wide canvas**
    (`video_poster.metric_center`) and compared against
    `DEDUP_METRIC_PX = 20` = **2.08 % of the width** → **1080p behaves
    exactly as before**, the other two join it.
  - `FrameScore.frame_w` carries the frame width (default
    `REFERENCE_FRAME_W` = 1920 = the historical 1080p behaviour).
  - The area-ratio half of the rule (≤ 1.35) was already relative → unchanged.
- **Only the middle 70 % of the video is sampled** (2026-12-05) —
  `video_poster.SAMPLE_WINDOW = 0.70`. The first 15 % (opening) and the last
  15 % (ending) have no usable frames, and decoding + JPEG-encoding +
  analysing them is wasted work.
  - Implemented with ffmpeg's **input** `-ss` / `-t` → the skipped 30 % is
    never even decoded.
  - The window needs the duration → the worker passes
    `info.duration_seconds` (from ffprobe); without it the whole video is
    sampled (old behaviour).
  - ⚠️ The yielded timestamps are **absolute** (`start + k / sample_fps`) —
    `extract_frame_at` seeks the *original* video with them.
- **`fps` filter must use `round=up`** (2026-12-05) — a **pre-existing** bug
  this round uncovered. The fps filter's default `round=near` picks frames
  **~0.42 s later** than the whole-second grid (10–12 frames at 24 fps),
  while `extract_frame_at` seeks to the frame **at-or-before** the timestamp
  → **the analysed frame and the saved poster were not the same frame**
  (the poster was 0.4 s early — a different shot after a fast cut).
  `round=up` makes them identical (verified for 24/25/30 fps source at
  0.5/1/2/2.5 fps sampling).
- **Sampling rate defaults to 1 fps** (2026-12-05; it was 2). A 10-minute 4K
  video: **~24 s → ~7 s** end-to-end (measured: analysis 0.78 s → 0.22 s on
  a 4K/20 s clip, ×30 for 10 min).
- **Face detection = YuNet** (`face_detection_yunet_2023mar.onnx`, **227 KB**, MIT).
  - **Side faces must be detected** → Haar cascades only find frontal faces.
  - **227 KB** → bundled into the exe, **no download at runtime**.
  - **OpenCV 4.12 ships `cv2.FaceDetectorYN`** → **no onnxruntime, no torch**.
  - ⚠️ Must be `2023mar` (fixed input shape); `2026may` is dynamic-input and
    needs OpenCV 5.x.
  - The model is found via `sys._MEIPASS/models/…` — the **same pattern** as
    `ffprobe/` (see `video_poster.yunet_model_path`).
- **Dependency**: `opencv-contrib-python-headless>=4.8,<5`
  - ⚠️ **contrib** — the main package has **no** `TrackerKCF`. ⚠️ But that reason
    is **stale** (2026-12-04): the implementation **never calls an OpenCV
    tracker** — 「出现时间最长」 comes from geometric track merging, not from
    `TrackerKCF`. contrib is a superset (installing it is still fine); the
    **`<5`** constraint below is the one that actually bites.
  - ⚠️ **<5** — OpenCV 5.1.0 **removed** `CascadeClassifier` and the bundled
    Haar XMLs (`cv2/data/` is empty).
  - OpenCV is **optional**: without it the GUI still starts and 「人物海报」
    shows a 「需要 OpenCV」 box with the install command.
- **No GPU needed**: the pipeline is pure CPU. Measured end-to-end on 4K
  (Apple M4 Max): **10 min of 4K → ~7 s** (was ~24 s before the 960-wide
  metrics / 1 fps / middle-70 % changes; the per-frame figure quoted in older
  notes — 124 fps, ≈ 1 min per hour-long video — was measured with the
  **native-resolution** metrics and no sampling window).
- **Directory creation**: `MainWindow.ensure_poster_dir()` is the **fourth**
  legitimate `makedirs` site (with `ensure_snapshot_dir` / `_move_files` /
  `_on_download`) — scanning and browsing must **never** create a directory.
- **Windows 上别弹 ffmpeg 命令行窗口** (2026-12-05, user report) — 人物海报
  一个视频要起**两次** ffmpeg (采样 `iter_sampled_frames` 的 `Popen` +
  每张海报 `extract_frame_at` 的 `run`) → 10 个视频 × 4 = **40 个黑框**,
  界面根本没法看。
  - 修法: `video_core.no_window_kwargs()` —— Windows 上给子进程
    `STARTUPINFO` + `SW_HIDE` + `CREATE_NO_WINDOW`; **非 Windows 返回
    `{}`** (macOS 上 `subprocess.STARTUPINFO` **根本不存在**, 无条件构造
    会 AttributeError → 逃出 except → worker 线程静默死亡, 2026-10-27
    踩过这个坑)。
  - ⚠️ **写法要统一**: 每个 `subprocess.run` / `Popen` 都直接写
    `**no_window_kwargs()`, 不要写成 `kwargs.update(...)` 再 `**kwargs`
    —— 断言脚本用 AST 静态检查这条规矩 (新写一个 ffmpeg 调用忘了藏
    窗口 → 那条断言会红)。`video_poster.py` 里是**惰性 import**
    (`from video_core import no_window_kwargs`), 免得循环导入。
  - 定帧截图那边 (`video_core.run_ffprobe` / `_run_extract`) **本来就有**
    这个保护 —— 人物海报是漏网的。
- **`ffprobe` must go through `video_core.get_ffprobe_path()`** (2026-12-06)
  — the bundled `ffprobe.exe` lives in `sys._MEIPASS/ffprobe/` and is **not
  on PATH** in the packaged build. `video_poster` used to hard-code
  `'ffprobe'` in two places → on the packaged Windows build the **black-bar
  detection and the whole source-spec probe silently failed** (four criteria
  biased: brightness / edge density / shot size / composition centre).
  `ffmpeg` was always fine (`video_poster.ffmpeg_path()` →
  `get_ffmpeg_path()`) — only ffprobe was missed.
- **The coarse pass and the fine pass share ONE scoring function**
  (`video_poster.analyse_frame`) — the coarse pass used to have its **own
  copy** of the detection + metrics + scoring block inside `analyze_video`,
  and the two drifted (4 places: the 640 cascade re-detect, the subtitle
  score for face-less frames, the black-bar `rect`, the scene correlation).
  `analyse_frame` now takes `scene_corr` and `cascade` so both callers
  share the code. ⚠️ **If you add a criterion, add it to `analyse_frame`**
  — putting it back inline in `analyze_video` re-creates the drift.
- **The exclusion helpers are the ones the pipeline actually calls**
  (`exclude_subtitle_frames` / `exclude_closed_eye_frames`) — the fine
  stage used to **re-implement** them inline, so the two public functions
  were **never called by the pipeline** and the assertion scripts were
  testing a dead copy. Now `_pick_best_in_window` calls them.
- **Every parameter control is disabled while a run is in flight** — the
  worker snapshots the parameters at start, so a control left enabled
  (「裁掉黑边」 and the output path used to be) silently did nothing.
- **Naming**: the worker is `_best_frames_worker`, **not** `_poster_worker` —
  that name already belongs to the 「下载海报」download worker, and a collision
  silently calls the wrong function. The message prefixes are `best_*` for the
  same reason (`poster_done` also collided).
- **Sampling is STREAMED, not slurped** (2026-12-04) — `iter_sampled_frames`
  reads ffmpeg's pipe **chunk by chunk** and splits frames on the JPEG EOI
  marker (`\xff\xd9` — JPEG byte-stuffs `0xFF` inside the scan, so `FFD9` can
  only occur at a frame's end).
  - ⚠️ The old code did `buf = proc.stdout.read()` — **the whole sample stream
    in memory at once**: 1080p ≈ **0.4 GB/hour**, 4K ≈ **1.8 GB/hour**
    (measured: ~50–60 KB per sampled frame at 2 fps → 7200 frames/hour), and
    that was **per worker thread**. Now the peak is **one frame** and does
    **not grow with the video's length** (asserted: 3× longer video → same peak).
  - `_STREAM_CHUNK = 64 KB` — the peak-memory / syscall-count compromise.
  - The consumer may stop early (break / exception) → the pipe is closed →
    ffmpeg dies on EPIPE; `proc.wait(timeout=10)` then `kill()` as a backstop.
  - A broken file now raises `RuntimeError('ffmpeg 读取失败 (返回码 N)')`
    instead of silently yielding zero frames.
- **Preview slots follow 「出图数」** (2026-12-04) — the slot count used to
  be **hard-coded to 3** while the spin box allowed 1–5 → the 4th/5th poster
  landed on disk but was **invisible and unclickable**. `_set_slot_count()`
  now adds/removes the `QLabel`s (and the layout entries) to match.
  - ⚠️ **They follow the LAST RUN's 出图数, not the spin box** (2026-12-06) —
    the parameters **don't take effect immediately** (see below), so the
    preview must keep showing what was actually produced. Before the first
    run there is nothing to show → the spin box value is used.
  - The two spin boxes are **disabled while running** — the worker captured
    their values at start, so changing them mid-run would desync the display
    from what was actually produced.
- **Poster parameters DON'T take effect immediately** (2026-12-06, user
  request) — 出图数 / 粗筛采样 / 排除字幕 / 排除闭眼 / 裁掉黑边 / 海报地址
  are **pending** until 「开始精选」 is pressed again. `PosterPanel` keeps
  `_applied` (the tuple used by the last run) and compares it with the
  current values; a difference shows an orange 「参数已更改」 label **and**
  puts the same sentence in the status line. Reverting a value clears the
  hint. ⚠️ The **preview area must not move** while a change is pending —
  that is why the slot count follows `_applied_limit`, not the spin box.
- **The poster panel is two rows** (2026-12-06) — row 1 = the parameters,
  row 2 = 「海报地址」 (it used to share row 1, which squeezed the path box).
- **Default output dir is a SIBLING of `snapshot`** (2026-12-04) — the code
  stripped **two** path components instead of one → the poster dir landed one
  level **above** the scanned folder. `strip_last_component()` (in `video_qt`)
  removes exactly one component and accepts **both** `/` and `\` (so a
  win32-style path also works when the app is driven on macOS).
- **Parallel width**: `POSTER_PARALLEL` = `max(2, min(8, cpu-2))` (「人物海报」)
  vs `DOWNLOAD_PARALLEL` = 3 (「下载海报」). ⚠️ They **used to share the name**
  `POSTER_PARALLEL` — the later definition won, so 「人物海报」 silently ran at
  3 instead of the intended per-core width. Two features, two names.
- **Failure messages are distinguishable** (2026-12-04) — 「没有找到合适的人物
  画面」 (no usable frame) vs 「原图写不出来 (检查输出目录)」 (a frame was
  picked but the PNG could not be written).

**人物海报：已知的取舍** (2026-12-05) — these are **deliberate choices, not
bugs**. Each one records *why* it is the way it is and *what changing it
would cost* — so the next person does not "fix" it by accident. The
user-visible side of the same list is in `docs/产品文档.md` §3.5.1
「已知限制」.

1. **YuNet sees a 320-long-edge thumbnail** (`YUNET_INPUT_SIZE`) — a face
   in 4K has to survive the downscale, so a 100 px face becomes 8 px and is
   **not detected**. Why 320: measured **356 fps** at that size, and it is
   accurate enough for normal footage. Cost of raising it to 640: **4× the
   pixels → roughly 4× the inference time** (the whole per-frame budget is
   ~3 ms at 320).
2. **The subject is the biggest face** (`max(faces, key=area)`) — picking
   "the main character" properly needs **identity** (a re-ID embedding plus
   clustering), which is another order of magnitude of engineering (another
   model, a vector store). The current rule approximates saliency with
   area. It also means **group scenes are not selected** (the 主体性 score
   penalises more than two faces).
3. **Scene-cut detection is pixel-level** (`histogram_correlation` is
   really `matchTemplate(TM_CCOEFF_NORMED)`) — a fast pan/whip drops the
   correlation and the frame is discarded. A histogram or perceptual hash
   would shrug that off, but "is this a cut" and "is this the same shot"
   are different questions; the current rule errs on the **strict** side
   (losing a good frame beats keeping a transition frame).
4. **Extraction uses an input seek** (`-ss` before `-i`, `extract_frame_at`)
   — cheap (no decoding from 0) and **frame-exact** (verified byte-for-byte
   against an exact frame index). An output seek decodes from the start
   instead → for a long 4K clip that is seconds to tens of seconds **per
   poster** (3 posters → 3×).
5. **The quality thresholds are calibrated for the 960-wide canvas** —
   `sharpness_score`'s `/300` and `clutter_score`'s `/30` are **not**
   resolution-free magic numbers: they match the values measured on a
   960-wide frame. Change `METRIC_WIDTH` → **re-calibrate both**.
6. **The dedup threshold is 2.08 % of the frame width** (`DEDUP_METRIC_PX`
   = 20 px on the 960-wide canvas) — chosen so that **1080p behaves exactly
   as it always did**. Tighten/loosen it and 4K + 720p follow.
   - ⚠️ **It only applies WITHIN a shot** (2026-12-05): across shots only the
     minimum time interval (`DEDUP_MIN_INTERVAL` = 3 s) is checked — the
     same face centred in a different shot is a **different picture**.
7. **The snapshot feature still does not sanitise file names** — 人物海报
   does (`video_core.safe_base_name`), but the snapshot writer **and** its
   readers (`parse_snapshot_filename` / `scan_existing_snapshots`) would
   have to change **together**, otherwise 「查看已有截图」 stops recognising
   the older files. That is a deliberate **debt**, not an oversight.
8. **The candidate pool is capped at 50** — since the tracks are now built
   over *all* frames with a face, the cap only decides how many frames are
   considered at the end; the real limit is `select_best`'s dedup. Raising
   it buys little.
9. **The shot-size (景别) bands were calibrated by eye on 3 clips** — 0.08 /
   0.36 / 0.54. They came from looking at real drama frames (a face at 37 %
   of the frame height is a *half-body* shot and a fine poster; at 56 % it is
   a close-up the user does not want). **More material → recalibrate**; the
   eval script prints the shot-size distribution of the output for exactly
   that reason.

**Poster dialog** — `PosterDialog(QDialog)`, opened from the main window's 下载海报 button (**the button is hidden as of 2026-11-28 — the entry is closed, the code is kept**). It reads a **spreadsheet of poster links** and downloads the images; it is **independent of the video scan** (no `video_results` needed).
- **Modeless** (`setModal(False)` + `show()`, not `exec()`): 「下载海报」and 「视频检测」are two **separate features** that merely share the main window. With the poster dialog open the main window still scans, sorts and moves files. The main window keeps the dialog in `self._poster_dialog` (a modeless dialog must be referenced or Python GC takes it away) and re-raises the existing one instead of opening a second. `finished(int)` → `_on_poster_dialog_finished(result=0)` — the slot **must** accept the int, or PySide raises and the reference is never cleared.
- **Zero third-party dependencies**: `.csv` via the stdlib `csv` module (encoding sniffed utf-8-sig → gbk → utf-8); `.xlsx` via a hand-written parser (`zipfile` + `ElementTree`: `xl/workbook.xml` → first sheet's `r:id` → `xl/_rels/workbook.xml.rels` → the sheet part; strings from `xl/sharedStrings.xml` or `inlineStr`; cell refs like `A1`/`AA1` map to column indexes). **Old binary `.xls` is not supported** — `read_tabular_document` raises `DocumentFormatError` telling the user to re-save as `.xlsx`/`.csv`. Rationale: the project has exactly one third-party dep (PySide6); adding openpyxl/xlrd would touch `build.bat`'s `pip install` and the PyInstaller bundle, and the packaged exe can only be verified on Windows.
- **Field guessing** is pure and testable: `guess_link_columns` returns **every** column that looks like a poster link (header-name hint **and** the values really look like URLs → else just the values → else *nothing*, so the user picks instead of the app silently downloading the wrong column); `guess_clipname_column` picks the **folder-name** column (header hints → a column whose value is the same on every row → first column); `guess_partname_column` picks the **file-name** column and **requires its values to differ per row** (header hints + varies → any varying non-link column → the clipname column). The UI shows **all columns as a row of checkboxes** (auto-checked ones are the detected ones) — a table can have several poster-link columns (竖版/横版…), so a single-select combo would not do.
- **Naming** — `render_filename(template, partname, imgcol)` substitutes `{partname}`/`{imgcol}` (and the `[partname]`/`[imgcol]` bracket spelling), then replaces the illegal filename chars `\ / : * ? " < > |` with `_`. `{imgcol}` is that link column's **name**, not its value — with several link columns each file gets its own column name (`星穹计划-竖版海报.jpg` / `星穹计划-横版海报.jpg`).
- **Two different sources** (2026-11-04): the **命名来源** combo (user-visible) feeds `{clipname}` → only the **folder** name. The `{partname}` (file name) column is **auto-picked** — no combo (the user asked to drop it): name-ish header **and** values differ per row → else a varying **text** (not numeric) non-link column → else any varying column. It must not be the same column as clipname: a clip name repeats on every row, so using it for file names made every poster land on the same file (later rows overwrote earlier ones). The picked column is reported in the status line (`文件名取自「集名」`).
- **Extension** — `extension_for_url(url, content_type)`: URL path suffix → `Content-Type` → `.jpg`.
- **Duplicate names** — `unique_poster_path(output_dir, base_name, ext, taken)` picks the first free `name.ext` / `name_1.ext` / `name_2.ext` (no chained `a_1_1` suffixes) and **claims** the name in `taken`. A name is "taken" if it is on disk **or** another thread in the same batch claimed it — so the check + claim must happen under one lock (`download_poster(..., taken=..., lock=...)` takes the lock; the network fetch stays outside it, so the 3 downloads really run in parallel).
- **Dialog layout** (2026-11-04, user-specified order): row 1 = 文档 + 浏览 + **开始分析**; row 2 = **命名来源** (combo, 160px wide) + **海报地址** + 浏览; row 3 = **海报命名规则** (template) + 「首行为字段名」 + 开始下载; row 4 = **海报链接字段** (a row of checkboxes, 40px tall, on its own row). Changing 命名来源 **recomputes 海报地址** (`_sync_out_dir(force=True)`) — the two are meant to move together.
- **The download button has three states** (2026-11-04): `开始下载` → `下载中` → (click) `继续下载` → (click) `下载中` → done → `开始下载`. Pausing is **between files**: the in-flight download finishes, no new one starts. The worker waits on a `threading.Event` between jobs (`_pause`); the cancel event still wins.
- The download runs on **plain daemon threads** (`_poster_worker`, same family as `_snapshot_worker`): one **job queue** + **`POSTER_PARALLEL` = 3 worker threads** pulling from it (2026-11-04: serial → 3 in parallel). The counters are shared under a `threading.Lock`; the message queue is **bounded (maxsize=20)** so a slow main thread applies back-pressure; the worker blocks on `put(timeout=…)` so a closed dialog can't wedge it forever. Closing the dialog cancels (the in-flight request is *not* killed). One failed row does not abort the batch; the summary is `下载完成：成功 N · 失败 M` plus the first 3 errors.
- Changing the document path or the 「首行为字段名」 checkbox **invalidates the analysis** (the download button greys out) — otherwise a stale document would be downloaded.


## Key design notes

- `get_ffprobe_path()` and `get_ffmpeg_path()` are wrapped in `@lru_cache(maxsize=1)` — the lookup happens once per process
- Relative paths are displayed as `./` for the scan root and `./A/B` for subfolders, with backslashes normalized to forward slashes for cross-platform consistency
- The relative path is concatenated with the file title in the first column (see `VideoTableModel._full_text`, key `title`)
- Title metadata is read from `format.tags` with case-insensitive key matching, falling back to the filename without extension
- The `scanning` flag + button state prevent re-entrant scans; drag-drop is also blocked while scanning (an info dialog is shown and the drop ignored)
- Container format: prefer the `format_name` token matching the file extension (e.g. an `.mp4` file with `format_name='mov,mp4,...'` resolves to `'mp4'`); fall back to the first token, then the extension, then `'N/A'`
- `DEFAULT_BITRATE_KBPS = 30000`, `DEFAULT_SAMPLE_RATE_KHZ = 48` — both editable from the UI; values are parsed with `parse_threshold()` and must be positive and finite
- Window: `1440x700`, `minsize(1000, 500)`, title `"视频检测v1.5.1"` (2026-12-10 用户指定的版本号 —— 比 v4.5 低, **别自作主张改成 v4.6**; 改这里要同时改产品文档 §4.1 与 CHANGELOG) (1440 = the sum of column widths 1382px fits without a horizontal scrollbar; a 1366px laptop screen does not fit the window — deliberate trade-off)
- `video_checker.py` uses **CRLF** line endings. Never rewrite it with a plain-LF write — use the Edit tool for precise replacements, and verify with `python3 -c "d=open('video_checker.py','rb').read(); c=d.count(b'\r\n'); print('bare LF:', d.count(b'\n')-c)"` (must be `0`).
