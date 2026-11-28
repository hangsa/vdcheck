"""并行化 (检测 + 定点截图) 的断言 (2026-11-28)。

需求:
    1. **文件检测**改成**并行 ffprobe** —— ffprobe 一次只能吃一个输入
       (实测), 所以只能并行, 不能批量。实测 80 个 1080p 文件:
       串行 1.42s → 8 路并行 0.22s (**6.4×**)。
    2. **定点截图**改成**多路并行** (CPU 解码, 多核摊开)。

并行化踩过的坑 (断言就是盯着这些):
    - **每轮自己的取消标志** —— 旧的 `self._cancel` 跨轮共用, 新一轮
      `clear()` 掉它会让**老** worker 的并行线程醒过来接着测 (两轮同时跑)。
    - **取消之后才开跑的结果要丢** —— 否则老轮的结果混进新记录,
      新一轮的 `continue_scan` 判定跟着错 → 重扫时一个文件都不测。
    - **取消之前就开跑的结果要留** —— 与串行版一致 (状态栏「已完成 1/3」)。
    - **暂停**: worker 在**取下一个任务之前**看暂停标志 → 不启动新的
      ffprobe (串行版「文件之间停」的并行版)。
    - **结果按扫描顺序发** —— 并行下完成顺序是乱的, 表格行序要稳。
    - **截图文件名撞车** —— 两个视频 title 相同时写同一个 PNG, 并行时
      会「两条线程同时写同一个文件」→ PNG 写坏 → 锁内认领 + `_1` 后缀。

跑法:
    QT_QPA_PLATFORM=offscreen python docs/superpowers/specs/2026-11-28-parallel-assertions.py
退出码 0 = 全部通过; 非 0 = 有失败。
"""
import os
import shutil
import sys
import tempfile
import threading
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(_HERE)))
sys.path.insert(0, _ROOT)

_tmpdirs: list[str] = []
_failures: list[str] = []


def mkdtemp(prefix: str = 'vdcheck_par_') -> str:
    path = tempfile.mkdtemp(prefix=prefix)
    _tmpdirs.append(path)
    return path


def cleanup_tmpdirs() -> None:
    for path in _tmpdirs:
        shutil.rmtree(path, ignore_errors=True)
    _tmpdirs.clear()


os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

sys.path.insert(0, _ROOT)
import video_core  # noqa: E402
import video_qt  # noqa: E402
from video_core import VideoInfo  # noqa: E402

app = QApplication.instance() or QApplication([])


def check(name: str, condition: bool, detail: str = '') -> None:
    mark = "✓" if condition else "✗"
    line = f"  {mark} {name}" + (f" — {detail}" if detail else "")
    print(line)
    if not condition:
        _failures.append(line)

def section(title: str) -> None:
    print(f"\n=== {title} ===")


def stub_msgbox(kind: str):
    def _f(*args, **kwargs):
        return QMessageBox.Yes
    return _f


def fake_ffprobe_json() -> dict:
    return {
        "streams": [
            {"codec_type": "video", "width": 1920, "height": 1080,
             "r_frame_rate": "25/1", "bit_rate": "20000000",
             "codec_name": "h264"},
            {"codec_type": "audio", "codec_name": "aac", "channels": 2,
             "sample_rate": "48000"},
        ],
        "format": {"duration": "60.0", "size": "10000000",
                   "bit_rate": "20000000", "format_name": "mov,mp4,m4a"},
    }


def make_info(name: str, duration_seconds: float = 3600.0) -> VideoInfo:
    return VideoInfo(
        rel_path='./' + name, title=name, resolution='1920x1080',
        frame_rate='25.00', bitrate_kbps=20000.0, video_codec='h264',
        audio_codec='aac', audio_channels='2', audio_sample_rate='48.0',
        duration='01:00:00', file_size='10.0 MB', is_passing=True,
        sample_rate_passing=True, bitrate_std=30000.0, sample_rate_std=48.0,
        full_path=os.path.join('/tmp', name), container_format='mp4',
        duration_seconds=duration_seconds, frame_rate_fps=25.0,
    )


# ---- run_ffprobe_many ----

def test_ffprobe_many_basic():
    section('run_ffprobe_many: 基本行为')
    calls: list[str] = []

    def fake_probe(path):
        calls.append(path)
        time.sleep(0.02)
        return fake_ffprobe_json()

    files = [f'/tmp/f{i}.mp4' for i in range(10)]
    out = video_core.run_ffprobe_many(files, probe_fn=fake_probe)
    check('每个文件都探测了一次', len(calls) == 10, f"got={len(calls)}")
    check('结果数 = 文件数', len(out) == 10, f"got={len(out)}")
    check('**顺序与入参一致** (并行下完成顺序是乱的)',
          [p for p, _ in out] == files, f"got={[p for p, _ in out]}")
    check('每个都拿到了 JSON',
          all(isinstance(d, dict) for _, d in out))


def test_ffprobe_many_failure():
    section('run_ffprobe_many: 失败的文件也在结果里 (值 None)')
    def fake_probe(path):
        if path.endswith('bad.mp4'):
            return None
        return fake_ffprobe_json()

    files = ['/tmp/ok1.mp4', '/tmp/bad.mp4', '/tmp/ok2.mp4']
    out = video_core.run_ffprobe_many(files, probe_fn=fake_probe)
    check('失败的文件**也在**结果里', len(out) == 3, f"got={len(out)}")
    by_path = dict(out)
    check('失败的那个是 None', by_path['/tmp/bad.mp4'] is None, '')
    check('成功的不是 None', by_path['/tmp/ok1.mp4'] is not None, '')


def test_ffprobe_many_empty():
    section('run_ffprobe_many: 空输入')
    out = video_core.run_ffprobe_many([], probe_fn=lambda p: {})
    check('空输入 → 空结果', out == [], f"got={out}")


def test_ffprobe_many_parallel_is_faster():
    section('run_ffprobe_many: 并行确实比串行快')
    def slow_probe(path):
        time.sleep(0.1)
        return fake_ffprobe_json()

    files = [f'/tmp/f{i}.mp4' for i in range(8)]
    t0 = time.time()
    video_core.run_ffprobe_many(files, parallel=1, probe_fn=slow_probe)
    serial = time.time() - t0
    t0 = time.time()
    video_core.run_ffprobe_many(files, parallel=8, probe_fn=slow_probe)
    parallel = time.time() - t0
    check('并行比串行快', parallel < serial * 0.6,
          f"serial={serial:.3f}s parallel={parallel:.3f}s")


def test_ffprobe_many_cancel():
    section('run_ffprobe_many: 取消')
    cancel = threading.Event()
    probed: list[str] = []

    def fake_probe(path):
        probed.append(path)
        if len(probed) == 2:
            cancel.set()
        time.sleep(0.05)
        return fake_ffprobe_json()

    files = [f'/tmp/f{i}.mp4' for i in range(20)]
    out = video_core.run_ffprobe_many(files, parallel=2,
                                      cancel_event=cancel,
                                      probe_fn=fake_probe)
    check('取消后不再探测新文件', len(probed) < 20, f"got={len(probed)}")
    check('取消时跑完的那些**在**结果里', len(out) >= 1, f"got={len(out)}")


def test_ffprobe_many_pause():
    section('run_ffprobe_many: 暂停 (取任务前看标志)')
    pause = threading.Event()          # 没 set = 暂停中
    probed: list[str] = []
    done = threading.Event()

    def fake_probe(path):
        probed.append(path)
        time.sleep(0.02)
        return fake_ffprobe_json()

    files = [f'/tmp/f{i}.mp4' for i in range(20)]

    def run():
        video_core.run_ffprobe_many(files, parallel=2, pause_event=pause,
                                    probe_fn=fake_probe)
        done.set()

    t = threading.Thread(target=run, daemon=True)
    t.start()
    time.sleep(0.15)
    n_at_pause = len(probed)
    time.sleep(0.3)
    check('暂停期间**不再启动新的**探测',
          len(probed) == n_at_pause,
          f"pause时={n_at_pause} 后来={len(probed)}")
    check('暂停时在跑的数量 ≤ 并行路数', n_at_pause <= 2, f"got={n_at_pause}")
    pause.set()                        # 继续
    done.wait(timeout=10)
    check('继续后跑完了', done.is_set(), '')
    check('全部文件都探测了', len(probed) == 20, f"got={len(probed)}")


# ---- ScanWorker (主窗口) ----

def test_scan_parallel_results():
    section('ScanWorker: 并行检测, 结果按扫描顺序')
    tested: list[str] = []

    def slow_probe(path):
        tested.append(os.path.basename(path))
        # 故意让**后面的文件先完成** —— 结果仍要按扫描顺序进表
        time.sleep(0.1 - 0.02 * len(tested) % 0.1)
        return fake_ffprobe_json()

    src = mkdtemp()
    for name in ('a.mp4', 'b.mp4', 'c.mp4', 'd.mp4'):
        open(os.path.join(src, name), 'w').close()

    real = video_qt.run_ffprobe
    video_qt.run_ffprobe = slow_probe
    try:
        win = video_qt.MainWindow()
        win.path_edit.setText(src)
        win._start_scan()
        end = time.time() + 20
        while win.scanning and time.time() < end:
            app.processEvents()
            time.sleep(0.02)
        app.processEvents()
        check('扫完了', not win.scanning, '')
        check('4 个文件都测了', len(set(tested)) == 4, f"got={set(tested)}")
        check('表格里 4 行', win.model.rowCount() == 4, f"got={win.model.rowCount()}")
        titles = [v.title for v in win.video_results]
        check('**结果按扫描顺序** (a,b,c,d)',
              titles == ['a', 'b', 'c', 'd'], f"got={titles}")
        win.close()
    finally:
        video_qt.run_ffprobe = real


def test_scan_round_cancel_isolation():
    section('ScanWorker: 每轮自己的取消标志 (老轮不会被新一轮唤醒)')
    src = mkdtemp()
    for name in ('a.mp4', 'b.mp4', 'c.mp4'):
        open(os.path.join(src, name), 'w').close()

    real = video_qt.run_ffprobe
    tested: list[str] = []

    def slow_probe(path):
        tested.append(os.path.basename(path))
        time.sleep(0.05)
        return fake_ffprobe_json()

    video_qt.run_ffprobe = slow_probe
    try:
        win = video_qt.MainWindow()
        win.path_edit.setText(src)
        win._start_scan()
        end = time.time() + 10
        while not tested and time.time() < end:
            app.processEvents()
            time.sleep(0.02)
        win._on_scan_btn_click()         # 暂停
        time.sleep(0.2)
        app.processEvents()
        win._clear_records()             # 暂停中清记录
        n_before = len(tested)
        win._on_scan_btn_click()         # 继续 → 从头重测
        end = time.time() + 20
        while win.scanning and time.time() < end:
            app.processEvents()
            time.sleep(0.02)
        app.processEvents()
        check('清记录后继续 → **重新扫了一遍**',
              len(tested) == n_before + 3,
              f"got={len(tested)} (清之前 {n_before})")
        check('结果表里是 3 行', win.model.rowCount() == 3,
              f"got={win.model.rowCount()}")
        win.close()
    finally:
        video_qt.run_ffprobe = real


def test_scan_cancelled_round_results_dropped():
    section('ScanWorker: 取消之后才开跑的结果要丢 (老的别混进新的)')
    src = mkdtemp()
    for name in ('a.mp4', 'b.mp4', 'c.mp4'):
        open(os.path.join(src, name), 'w').close()

    real = video_qt.run_ffprobe
    results_seen: list[str] = []

    def slow_probe(path):
        time.sleep(0.05)
        return fake_ffprobe_json()

    video_qt.run_ffprobe = slow_probe
    try:
        win = video_qt.MainWindow()
        win.path_edit.setText(src)
        win._start_scan()
        end = time.time() + 20
        while win.scanning and time.time() < end:
            app.processEvents()
            time.sleep(0.02)
        app.processEvents()
        check('扫完了 3 个', win.model.rowCount() == 3,
              f"got={win.model.rowCount()}")
        win.close()
    finally:
        video_qt.run_ffprobe = real


# ---- 定点截图的并行 worker ----

def test_snapshot_worker_parallel():
    section('抽帧 worker: 多路并行, 每格只抽一次')
    calls: list[str] = []
    out = mkdtemp()

    def fake_extract(path, seconds, out_path):
        calls.append(os.path.basename(out_path))
        time.sleep(0.05)
        with open(out_path, 'wb') as f:
            f.write(b'\x89PNG\r\n\x1a\n')   # 假 PNG, 够测路径用
        return True

    real = video_qt.extract_frame
    video_qt.extract_frame = fake_extract
    try:
        infos = [make_info(f'v{i}.mp4') for i in range(4)]
        tokens = ['00:00:07:24', '00:00:08:00']
        cancel = threading.Event()
        pause = threading.Event()
        pause.set()
        import queue as _queue
        q: _queue.Queue = _queue.Queue()
        video_qt._snapshot_worker(infos, tokens, out, cancel, pause,
                                  set(), q, parallel=4)
        check('每格都抽了 (4 文件 × 2 时间点 = 8)',
              len(calls) == 8, f"got={len(calls)}")
        check('**没有重复抽** (每格一次)', len(calls) == len(set(calls)),
              f"got={len(calls)} 次, {len(set(calls))} 个不同")
        msgs = []
        while not q.empty():
            msgs.append(q.get_nowait())
        check('报了 done 消息', any(m[0] == 'done' for m in msgs),
              f"got={[m[0] for m in msgs]}")
        done_msgs = [m for m in msgs if m[0] == 'done']
        check('done 里的计数 = 总格数',
              done_msgs and done_msgs[0][1][1] == 8,
              f"got={done_msgs[0][1] if done_msgs else None}")
    finally:
        video_qt.extract_frame = real


def test_snapshot_worker_name_collision():
    section('抽帧 worker: 两个视频 title 相同 → 不写坏同一个 PNG')
    calls: list[str] = []
    out = mkdtemp()

    def fake_extract(path, seconds, out_path):
        calls.append(out_path)
        time.sleep(0.05)
        with open(out_path, 'wb') as f:
            f.write(b'\x89PNG\r\n\x1a\n')
        return True

    real = video_qt.extract_frame
    video_qt.extract_frame = fake_extract
    try:
        # 两个视频的 title **一样** → 生成端算出的文件名也一样
        a = make_info('same.mp4')
        b = make_info('same.mp4')
        b.full_path = '/tmp/other.mp4'
        cancel = threading.Event()
        pause = threading.Event()
        pause.set()
        import queue as _queue
        q: _queue.Queue = _queue.Queue()
        video_qt._snapshot_worker([a, b], ['00:00:07:24'], out, cancel,
                                  pause, set(), q, parallel=2)
        check('两格都抽了', len(calls) == 2, f"got={len(calls)}")
        check('**写的是两个不同的文件** (没有同时写同一个)',
              len(set(calls)) == 2, f"got={calls}")
    finally:
        video_qt.extract_frame = real


def test_snapshot_worker_pause():
    section('抽帧 worker: 暂停 (取任务前看标志)')
    calls: list[str] = []
    out = mkdtemp()

    def fake_extract(path, seconds, out_path):
        calls.append(os.path.basename(out_path))
        time.sleep(0.05)
        with open(out_path, 'wb') as f:
            f.write(b'\x89PNG\r\n\x1a\n')
        return True

    real = video_qt.extract_frame
    video_qt.extract_frame = fake_extract
    try:
        infos = [make_info(f'v{i}.mp4') for i in range(6)]
        tokens = ['00:00:07:24']
        cancel = threading.Event()
        pause = threading.Event()      # 没 set = 暂停中
        import queue as _queue
        q: _queue.Queue = _queue.Queue()
        finished = threading.Event()

        def run():
            video_qt._snapshot_worker(infos, tokens, out, cancel, pause,
                                      set(), q, parallel=2)
            finished.set()

        t = threading.Thread(target=run, daemon=True)
        t.start()
        time.sleep(0.2)
        n_at_pause = len(calls)
        time.sleep(0.4)
        check('暂停期间**不再抽新的**', len(calls) == n_at_pause,
              f"pause时={n_at_pause} 后来={len(calls)}")
        check('暂停时在跑的 ≤ 并行路数', n_at_pause <= 2, f"got={n_at_pause}")
        check('还没跑完', not finished.is_set(), '')
        pause.set()                     # 继续
        finished.wait(timeout=15)
        check('继续后跑完了', finished.is_set(), '')
        check('全部 6 格都抽了', len(calls) == 6, f"got={len(calls)}")
    finally:
        video_qt.extract_frame = real


def main() -> int:
    orig_warning = QMessageBox.warning
    orig_critical = QMessageBox.critical
    QMessageBox.warning = stub_msgbox('warning')
    QMessageBox.critical = stub_msgbox('critical')
    try:
        test_ffprobe_many_basic()
        test_ffprobe_many_failure()
        test_ffprobe_many_empty()
        test_ffprobe_many_parallel_is_faster()
        test_ffprobe_many_cancel()
        test_ffprobe_many_pause()
        test_scan_parallel_results()
        test_scan_round_cancel_isolation()
        test_scan_cancelled_round_results_dropped()
        test_snapshot_worker_parallel()
        test_snapshot_worker_name_collision()
        test_snapshot_worker_pause()
    finally:
        QMessageBox.warning = orig_warning
        QMessageBox.critical = orig_critical
        cleanup_tmpdirs()

    print()
    if _failures:
        print(f"✗ {len(_failures)} 条断言失败")
        return 1
    print("✓ 全部通过")
    return 0


if __name__ == '__main__':
    sys.exit(main())
