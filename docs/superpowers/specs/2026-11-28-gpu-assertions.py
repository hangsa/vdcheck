"""GPU 硬件解码加速的断言 (2026-11-28)。

需求:
    定点截图改成可以用 **GPU 硬件解码**抽帧 (主后端 d3d11va),
    界面上加「使用 GPU 加速」勾选框 (默认勾), 并按后端调整并行路数。

⚠️ **本脚本在 macOS 上跑** —— 本机 ffmpeg 的 `-hwaccels` 只列出
   `videotoolbox` / `vulkan`, **没有 d3d11va** (那是 Windows 的后端),
   所以**真 GPU 路径在这台机器上必然失败**。
   → 这里测的是**逻辑**: 探测、后端表、参数拼装、**失败回退**、
     勾选框、并行路数、连续失败自动切 CPU。
   → **真 GPU 跑通 / 像素级一致 / 实际加速比 → 必须在 Windows 上验**
     (清单见 CLAUDE.md 的「Windows 实机验证清单」)。

并行化踩出来的坑 (断言就是盯着这些):
    - **hwaccel 与滤镜必须成对** —— scale_cuda 只吃 cuda 帧, scale 只吃软件帧。
      混搭会报 "Impossible to convert between the formats"。
    - **必须显式写 `-hwaccel_output_format`** —— 不写会**静默退回软解**
      (看着成功, 其实没走 GPU)。
    - **不支持硬解的文件 → GPU 路径直接失败, 无输出** (不是变慢)
      → **逐文件回退 CPU** 是必须的。
    - **连续失败 → 关掉 GPU**, 剩下的走 CPU (免得每个文件白花一次失败开销)。

跑法:
    QT_QPA_PLATFORM=offscreen python docs/superpowers/specs/2026-11-28-gpu-assertions.py
退出码 0 = 全部通过; 非 0 = 有失败。
"""
import os
import shutil
import sys
import tempfile
import threading
import time
import inspect

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(_HERE)))
sys.path.insert(0, _ROOT)

_tmpdirs: list[str] = []
_failures: list[str] = []


def mkdtemp(prefix: str = 'vdcheck_gpu_') -> str:
    path = tempfile.mkdtemp(prefix=prefix)
    _tmpdirs.append(path)
    return path


def cleanup_tmpdirs() -> None:
    for path in _tmpdirs:
        shutil.rmtree(path, ignore_errors=True)
    _tmpdirs.clear()


os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

import video_core  # noqa: E402
import video_qt  # noqa: E402
from video_core import VideoInfo  # noqa: E402

app = QApplication.instance() or QApplication([])


def check(name: str, condition: bool, detail: str = "") -> None:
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


def stub_question(parent, title, text, *args, **kwargs):
    """「抽帧中关闭」等二次确认 —— 一律答「是」, 别把测试卡在模态框上。"""
    return QMessageBox.Yes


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


# ---- 后端表 ----

def test_backend_table():
    section('后端表: 结构与参数')
    backends = video_core.HW_BACKENDS
    check('后端表非空', len(backends) > 0, f"got={len(backends)}")
    check('**主路径是 d3d11va** (Windows 通用)',
          backends[0].name == 'd3d11va', f"got={backends[0].name}")
    names = [b.name for b in backends]
    check('后端名不重复', len(names) == len(set(names)), f"got={names}")
    for b in backends:
        check(f'{b.name}: 有 hwaccel 值', bool(b.hwaccel), f"got={b.hwaccel!r}")
        check(f'{b.name}: **显式指定 output_format** (不写会静默退回软解!)',
              bool(b.output_format), f"got={b.output_format!r}")
        args = b.input_args()
        check(f'{b.name}: input_args 里有 -hwaccel {b.hwaccel}',
              '-hwaccel' in args and b.hwaccel in args, f"got={args}")
        check(f'{b.name}: input_args 里有 -hwaccel_output_format',
              '-hwaccel_output_format' in args, f"got={args}")


def test_backend_filter_pairing():
    section('后端表: hwaccel 与滤镜链**成对** (混搭会报错)')
    for b in video_core.HW_BACKENDS:
        if b.name == 'cuda':
            check('cuda: 用 scale_cuda (只吃 cuda 帧)',
                  'scale_cuda' in b.vf, f"got={b.vf!r}")
            check('cuda: scale_cuda 后面有 hwdownload (拷回系统内存)',
                  'hwdownload' in b.vf.split('scale_cuda')[1],
                  f"got={b.vf!r}")
        else:
            check(f'{b.name}: 用普通 scale (软件缩放)',
                  'scale=' in b.vf and 'scale_cuda' not in b.vf,
                  f"got={b.vf!r}")
            check(f'{b.name}: 有 hwdownload (拷回系统内存)',
                  'hwdownload' in b.vf, f"got={b.vf!r}")
        check(f'{b.name}: 缩放到 EXTRACT_THUMB_W',
              str(video_core.EXTRACT_THUMB_W) in b.vf, f"got={b.vf!r}")


def test_cpu_vf():
    section('CPU 滤镜链')
    check('CPU_VF 是普通 scale',
          video_core.CPU_VF == f'scale={video_core.EXTRACT_THUMB_W}:-1',
          f"got={video_core.CPU_VF!r}")
    check('CPU_VF 里**没有** hwdownload (不需要)',
          'hwdownload' not in video_core.CPU_VF, f"got={video_core.CPU_VF!r}")


# ---- 探测 ----

def test_detect_non_win32():
    section('探测: 非 Windows 返回空 (纯 CPU)')
    if sys.platform == 'win32':
        print("  (跳过 —— 本机是 Windows)")
        return
    backends = video_core.detect_hw_backends()
    check('非 win32 → 返回空元组', backends == (), f"got={backends}")


def test_detect_never_raises():
    section('探测: ffmpeg 不可用时不抛异常')
    real = video_core.get_ffmpeg_path
    video_core.get_ffmpeg_path = lambda: '/nonexistent/ffmpeg-xyz'
    try:
        video_core.detect_hw_backends.cache_clear()
        backends = video_core.detect_hw_backends()
        check('ffmpeg 不存在 → 返回空 (不抛异常)', backends == (),
              f"got={backends}")
    finally:
        video_core.get_ffmpeg_path = real
        video_core.detect_hw_backends.cache_clear()


def test_detect_cached():
    section('探测: 结果被缓存 (不能每个文件跑一次 subprocess)')
    calls = {'n': 0}
    real = video_core._probe_ffmpeg_support

    def counting_probe(flag):
        calls['n'] += 1
        return real(flag)

    video_core._probe_ffmpeg_support = counting_probe
    video_core.detect_hw_backends.cache_clear()
    try:
        video_core.detect_hw_backends()
        n_after_first = calls['n']
        video_core.detect_hw_backends()
        video_core.detect_hw_backends()
        check('第二次/第三次调用**不再**跑 subprocess',
              calls['n'] == n_after_first,
              f"第一次 {n_after_first} 次, 共 {calls['n']} 次")
        if sys.platform == 'win32':
            check('第一次至少探了 1 次 (Windows 上真的探了)',
                  n_after_first >= 1, f"got={n_after_first}")
        else:
            # 非 Windows 直接返回空元组 —— **根本不探测** (探测也没用)
            check('非 Windows 根本不探测 (省掉两次 subprocess)',
                  n_after_first == 0, f"got={n_after_first}")
    finally:
        video_core._probe_ffmpeg_support = real
        video_core.detect_hw_backends.cache_clear()


# ---- extract_frame 的回退 ----

def test_extract_frame_backward_compatible():
    section('extract_frame: 向后兼容 (老调用方式不受影响)')
    import inspect
    sig = inspect.signature(video_core.extract_frame)
    check('backend 是**可选**参数', sig.parameters['backend'].default is None,
          f"got={sig}")
    check('前三个参数没变',
          list(sig.parameters)[:3] == ['input_path', 'seconds', 'output_path'],
          f"got={list(sig.parameters)}")


def test_extract_frame_gpu_fallback():
    section('extract_frame: GPU 失败 → 自动回退 CPU (出图成功)')
    # 造一个**必然失败**的后端 (macOS 上没有 d3d11va)
    fake = video_core.HwBackend(
        'd3d11va', 'd3d11va', 'd3d11',
        'hwdownload,format=nv12,scale=640:-1')
    # 用一个真的视频文件 (造一个最小的)
    src = _make_tiny_video()
    if src is None:
        print("  (跳过 —— 本机没有 ffmpeg, 造不出测试视频)")
        return
    out = os.path.join(mkdtemp(), 'out.png')
    ok = video_core.extract_frame(src, 0.5, out, backend=fake)
    # 本机上 GPU 必然失败 → 应该回退 CPU 成功
    check('GPU 失败后回退 CPU → 仍然出图', ok, f"got={ok}")
    check('文件真的生成了', os.path.exists(out))


def test_extract_frame_cpu_only():
    section('extract_frame: 纯 CPU 路径 (backend=None)')
    src = _make_tiny_video()
    if src is None:
        print("  (跳过 —— 本机没有 ffmpeg)")
        return
    out = os.path.join(mkdtemp(), 'cpu.png')
    ok = video_core.extract_frame(src, 0.5, out)
    check('CPU 路径出图', ok and os.path.exists(out), f"got={ok}")


def _make_tiny_video():
    """造一个最小的可解码视频 (用 ffmpeg 的 lavfi)。失败返回 None。"""
    import subprocess
    out = os.path.join(mkdtemp(), 'tiny.mp4')
    try:
        result = subprocess.run(
            [video_core.get_ffmpeg_path(), '-y', '-f', 'lavfi',
             '-i', 'testsrc=duration=1:size=320x240:rate=10',
             '-pix_fmt', 'yuv420p', out],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0 or not os.path.exists(out):
        return None
    return out


# ---- worker 的 GPU 处理 ----

def test_worker_backend_param():
    section('worker: 接受 backend 参数')
    import inspect
    sig = inspect.signature(video_qt._snapshot_worker)
    check('worker 有 backend 参数', 'backend' in sig.parameters,
          f"got={list(sig.parameters)}")
    check('backend 默认 None (纯 CPU)', sig.parameters['backend'].default is None,
          f"got={sig}")


def test_worker_gpu_fail_switches_to_cpu():
    section('worker: GPU 连续失败 → 自动切 CPU')
    out = mkdtemp()
    # 一个**必然失败**的 GPU 后端 + 一个**也失败**的 extract_frame
    # (模拟「GPU 走不通, 连 CPU 也抽不出来」) → 连续失败到阈值 → 关掉 GPU
    calls: list = []

    def failing_extract(path, seconds, out_path, backend=None):
        calls.append(backend)
        return False

    fake_backend = video_core.HwBackend(
        'd3d11va', 'd3d11va', 'd3d11', 'hwdownload,format=nv12')
    real = video_qt.extract_frame
    # ⚠️ **基准测试也要能换掉** (2026-11-30) —— worker 现在会先实测
    # 「GPU 划不划算」。这里让基准说「GPU 划算」, 好让这个测试聚焦在
    # 「连续失败 → 关 GPU」这条逻辑上。
    real_bench = video_core.benchmark_extract_strategies
    video_core.benchmark_extract_strategies = lambda p, s: (True, 0.01)
    video_qt.extract_frame = failing_extract
    try:
        import queue as _queue
        q: _queue.Queue = _queue.Queue()
        cancel = threading.Event()
        pause = threading.Event()
        pause.set()
        infos = [make_info(f'v{i}.mp4') for i in range(8)]
        video_qt._snapshot_worker(infos, ['00:00:07:24'], out, cancel, pause,
                                  set(), q, parallel=1, backend=fake_backend)
        msgs = []
        while not q.empty():
            msgs.append(q.get_nowait())
        backend_msg = [m for m in msgs if m[0] == 'backend']
        check('报了 backend 消息', len(backend_msg) == 1,
              f"got={[m[0] for m in msgs]}")
        check('连续失败后**关掉了 GPU** (backend 报 None)',
              backend_msg and backend_msg[0][1] is None,
              f"got={backend_msg[0][1] if backend_msg else None}")
        # 前几次用 GPU, 后面的应该是 None (CPU)
        check('后面的调用确实不带 GPU 后端了',
              any(b is None for b in calls), f"got={calls}")
        check('前几次是带 GPU 后端的',
              any(b is fake_backend for b in calls), f"got={calls}")
    finally:
        video_qt.extract_frame = real
        video_core.benchmark_extract_strategies = real_bench


def test_worker_cpu_path_no_backend_kwarg():
    section('worker: CPU 路径**不传** backend 参数 (兼容老断言脚本)')
    seen: list = []

    def recording_extract(path, seconds, out_path):
        # 只接受**三个**参数 —— 传 backend= 就会 TypeError
        seen.append(out_path)
        with open(out_path, 'wb') as f:
            f.write(b'\x89PNG\r\n\x1a\n')
        return True

    out = mkdtemp()
    real = video_qt.extract_frame
    video_qt.extract_frame = recording_extract
    try:
        import queue as _queue
        q: _queue.Queue = _queue.Queue()
        cancel = threading.Event()
        pause = threading.Event()
        pause.set()
        infos = [make_info(f'v{i}.mp4') for i in range(3)]
        video_qt._snapshot_worker(infos, ['00:00:07:24'], out, cancel, pause,
                                  set(), q, parallel=2, backend=None)
        check('CPU 路径调用成功 (没抛 TypeError)', len(seen) == 3,
              f"got={len(seen)}")
    finally:
        video_qt.extract_frame = real


def test_gpu_parallel_count():
    section('并行路数: GPU 模式比 CPU 少')
    cpu_n = video_qt.SNAPSHOT_PARALLEL
    gpu_n = video_qt.SNAPSHOT_PARALLEL_GPU
    check('GPU 路数 ≤ CPU 路数', gpu_n <= cpu_n,
          f"gpu={gpu_n} cpu={cpu_n}")
    check('GPU 路数 = 2 (用户拍板)', gpu_n == 2, f"got={gpu_n}")
    check('GPU 路数 ≥ 1', gpu_n >= 1, f"got={gpu_n}")


# ---- 界面 ----

def test_gpu_checkbox():
    section('界面: 「使用 GPU」勾选框')
    win = video_qt.MainWindow()
    out = mkdtemp()
    try:
        dlg = video_qt.SnapshotDialog(win, [make_info('a.mp4')], out)
        check('有「使用 GPU」勾选框', hasattr(dlg, 'gpu_check'))
        # 2026-12-05 用户要求: **默认不勾** —— 硬解不一定更快
        # (硬件解码器不会跳帧, 长 GOP 的文件走 GPU 反而慢好几倍),
        # 默认走 CPU 才是稳的那条路。
        check('**默认不勾** (2026-12-05)', not dlg.gpu_check.isChecked(),
              f"got={dlg.gpu_check.isChecked()}")
        # 2026-11-30 用户要求: 文案改成「使用 GPU」(原为「使用 GPU 加速」)
        check('文案是「使用 GPU」',
              dlg.gpu_check.text() == '使用 GPU',
              f"got={dlg.gpu_check.text()!r}")
        dlg.close()
    finally:
        win.close()


def test_status_shows_backend():
    section('界面: 状态行标出 GPU / CPU')
    win = video_qt.MainWindow()
    out = mkdtemp()
    try:
        dlg = video_qt.SnapshotDialog(win, [make_info('a.mp4')], out)
        dlg._state = 'running'
        dlg._active_backend = None
        dlg._update_status(1, 10, 'x.mp4')
        check('CPU 时状态行带 [CPU]', '[CPU]' in dlg.status_label.text(),
              f"got={dlg.status_label.text()!r}")
        fake = video_core.HwBackend('d3d11va', 'd3d11va', 'd3d11', 'x')
        dlg._active_backend = fake
        dlg._update_status(1, 10, 'x.mp4')
        check('GPU 时状态行带 [GPU]', '[GPU]' in dlg.status_label.text(),
              f"got={dlg.status_label.text()!r}")
        dlg.close()
    finally:
        win.close()


def test_gpu_checkbox_off_forces_cpu():
    section('界面: 取消勾选 → worker 拿到 backend=None (强制 CPU)')
    win = video_qt.MainWindow()
    out = mkdtemp()
    try:
        dlg = video_qt.SnapshotDialog(win, [make_info('a.mp4')], out)
        seen: list = []

        def recording_extract(path, seconds, out_path, backend=None):
            seen.append(backend)
            with open(out_path, 'wb') as f:
                f.write(b'\x89PNG\r\n\x1a\n')
            return True

        real = video_qt.extract_frame
        real_detect = video_qt.detect_hw_backends
        # 假装探测到了 GPU 后端 (否则本机测不到「勾选」的作用)
        fake = video_core.HwBackend('d3d11va', 'd3d11va', 'd3d11', 'x')
        video_qt.detect_hw_backends = lambda: (fake,)
        video_qt.extract_frame = recording_extract
        try:
            dlg.gpu_check.setChecked(False)
            dlg._start_snap(resume=False)
            end = time.time() + 10
            while dlg._state == 'running' and time.time() < end:
                app.processEvents()
                time.sleep(0.02)
            check('取消勾选 → 传的 backend 是 None',
                  seen and all(b is None for b in seen), f"got={seen}")
        finally:
            video_qt.extract_frame = real
            video_qt.detect_hw_backends = real_detect
        dlg.close()
    finally:
        win.close()


def test_gpu_uses_output_seek() -> None:
    """GPU 路径的 `-ss` 必须在 `-i` **之后** (输出 seek)。

    为什么 (2026-11-30, 用户报告「探测到 d3d11va 但跑出来是 CPU」):
      · **输入 seek** (`-ss` 在 `-i` 前) = 让 ffmpeg 跳到那个时间点, 它会
        从关键帧解起再丢掉中间的帧 → 硬件解码器要在 seek 过程中**反复
        重置**, D3D11VA 上这一步很容易失败; 而且抽出来的可能是**目标时间
        之前**的帧
      · **输出 seek** (`-ss` 在 `-i` 后) = 正常从头解, 到点了取帧 → 硬件
        解码器一路顺畅, 抽出来的就是目标那一帧
    CPU 路径**保持输入 seek** (它本来就工作正常, 而且快得多)。
    """
    captured: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        captured.append(list(cmd))
        return type('R', (), {'returncode': 0, 'stderr': b''})()

    real_run = video_core.subprocess.run
    video_core.subprocess.run = fake_run
    try:
        backend = video_core.HW_BACKENDS[0]
        video_core._run_extract('in.mp4', 5.0, 'out.png', backend)
        video_core._run_extract('in.mp4', 5.0, 'out.png', None)
    finally:
        video_core.subprocess.run = real_run

    check('抓到两条命令', len(captured) == 2, f"got={len(captured)}")
    if len(captured) != 2:
        return

    gpu_cmd, cpu_cmd = captured
    try:
        gi = gpu_cmd.index('-i')
        gss = gpu_cmd.index('-ss')
    except ValueError:
        check('GPU 命令里有 -i 和 -ss', False, f'cmd={gpu_cmd}')
        return
    check('GPU: -ss 在 -i **之后** (输出 seek)', gss > gi,
          f'-ss@{gss} -i@{gi}')

    try:
        ci = cpu_cmd.index('-i')
        css = cpu_cmd.index('-ss')
    except ValueError:
        check('CPU 命令里有 -i 和 -ss', False, f'cmd={cpu_cmd}')
        return
    check('CPU: -ss 在 -i **之前** (输入 seek, 保持原样)', css < ci,
          f'-ss@{css} -i@{ci}')


def test_gpu_error_is_reported() -> None:
    """GPU 失败的原因必须**留下来** (不被 CPU 的结果覆盖)。

    用户报告「探测到 d3d11va 但跑出来是 CPU」时, **这个才是要查的东西**。
    之前 stderr 被接走就扔了 → 完全无从查起。
    """
    check('video_core 有 LAST_GPU_ERROR', hasattr(video_core, 'LAST_GPU_ERROR'),
          '缺这个 → GPU 失败原因无处可查')
    check('video_core 有 LAST_EXTRACT_ERROR',
          hasattr(video_core, 'LAST_EXTRACT_ERROR'),
          '缺这个 → 抽帧失败原因无处可查')

    # 造一个 GPU 失败、CPU 成功的场景
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        is_gpu = '-hwaccel' in cmd
        if is_gpu:
            return type('R', (), {'returncode': 1, 'stderr': b'GPU boom'})()
        # CPU 成功
        out = cmd[-1]
        try:
            open(out, 'wb').close()
        except OSError:
            pass
        return type('R', (), {'returncode': 0, 'stderr': b''})()

    real_run = video_core.subprocess.run
    video_core.subprocess.run = fake_run
    try:
        backend = video_core.HW_BACKENDS[0]
        ok = video_core.extract_frame('in.mp4', 5.0, 'out.png', backend=backend)
    finally:
        video_core.subprocess.run = real_run

    check('GPU 失败 + CPU 成功 → 返回 True', ok, f'got={ok}')
    check('LAST_GPU_ERROR 里有 GPU 的失败原因',
          'GPU boom' in video_core.LAST_GPU_ERROR,
          f"got={video_core.LAST_GPU_ERROR!r}")
    check('LAST_GPU_ERROR 里有失败的那条命令',
          '-hwaccel' in video_core.LAST_GPU_ERROR,
          f"got={video_core.LAST_GPU_ERROR!r}")


def test_worker_reports_gpu_error() -> None:
    """worker 跑完 (GPU 被关掉) 时, 要把失败原因报回主线程。"""
    src = inspect.getsource(video_qt._snapshot_worker)
    check("worker 报了 ('gpu_error', ...)",
          "'gpu_error'" in src,
          '缺这个 → 界面只显示 [CPU], 用户不知道为什么')


def test_gpu_error_message_order() -> None:
    """`backend` / `gpu_error` 必须排在 `done` **前面**。

    主线程按顺序处理队列 —— `_on_snap_done` (在 `done` 时触发) 要用
    `_active_backend` 显示 [GPU]/[CPU]、还要用 `_gpu_error` 弹窗。
    先放 `done` 的话, 那两个值都还是**旧的** → 状态行显示错、弹窗不弹。
    """
    src = inspect.getsource(video_qt._snapshot_worker)
    i_backend = src.find("result_queue.put(('backend'")
    i_gpuerr = src.find("result_queue.put(('gpu_error'")
    i_done = src.find("result_queue.put(('done'")
    check('三条消息都存在', -1 not in (i_backend, i_gpuerr, i_done),
          f"backend@{i_backend} gpu_error@{i_gpuerr} done@{i_done}")
    if -1 in (i_backend, i_gpuerr, i_done):
        return
    check('backend 排在 done 前面', i_backend < i_done,
          f'backend@{i_backend} done@{i_done}')
    check('gpu_error 排在 done 前面', i_gpuerr < i_done,
          f'gpu_error@{i_gpuerr} done@{i_done}')


def test_detect_does_not_use_bogus_hwdecoders() -> None:
    """探测**不能**查 `-hwdecoders` (2026-11-30 修的真凶)。

    `-hwdecoders` 这个选项**在 FFmpeg 里根本不存在** —— 查源码
    `fftools/ffmpeg_opt.c`: 有 `hwaccels` (show_hwaccels), **没有**
    `hwdecoders`。所以 ffmpeg 打印 "Unrecognized option 'hwdecoders'"
    并且**返回码非 0** → 之前的探测逻辑「返回码非 0 → 不支持」→
    **`detect_hw_backends()` 返回空元组** → 界面显示 [CPU],
    **而且 GPU 根本没被试过** → 没有失败原因、没有弹窗。

    用户报告的现象正是「构建时列出了 d3d11va, 跑起来却是 CPU, 也没弹窗」。
    """
    import inspect as _inspect
    src = _inspect.getsource(video_core.detect_hw_backends)
    # 只看**代码** (去掉 docstring) —— docstring 里可以**提到**这个选项
    # (就是在警告别用它), 但**代码里不能调用**它。
    code = src.split('"""')[-1] if src.count('"""') >= 2 else src
    check('detect_hw_backends 的**代码**里没有探测 -hwdecoders',
          '-hwdecoders' not in code,
          '这个选项在 FFmpeg 里不存在 → 探测永远失败 → 永远走 CPU')
    check('detect_hw_backends 查的是 -hwaccels',
          '-hwaccels' in src,
          '缺了它就没有任何可用信息')


def test_probe_returns_empty_on_unknown_option() -> None:
    """探测一个**不存在的选项**时, 必须返回空串 (而不是错误文本)。"""
    out = video_core._probe_ffmpeg_support('-hwdecoders')
    check('探测不存在的选项 → 返回空串',
          out == '' or 'Unrecognized' not in out,
          f"got={out!r}")


def test_benchmark_picks_the_faster_strategy() -> None:
    """实测「GPU 划不划算」→ 不划算就走 CPU (2026-11-30)。

    用户实测: RTX 3060 上 GPU 反而**更慢**。根因不是 GPU 不行, 而是
    抽**一帧**的成本大头是**定位** —— 硬件解码器在 seek 上要**反复重置**,
    而 CPU 解码器可以直接跳到关键帧再丢帧。

    实测数据 (4K 长 GOP, macOS videotoolbox 当替身):
        目标位置 | CPU   | GPU
        ---------|-------|------
        文件开头 | 0.07s | 0.23s   ← GPU 慢 3×
        20 秒处  | 0.48s | 2.93s   ← GPU 慢 6×

    → **不能假设 GPU 更快**, 要**实测**。
    """
    check('video_core 有 benchmark_extract_strategies',
          hasattr(video_core, 'benchmark_extract_strategies'),
          '缺这个 → 还是靠猜, 用户那种机器上会更慢')

    # 造一个「GPU 慢很多」的假环境
    def fake_run_extract(path, seconds, out_path, backend):
        if backend is None:
            time.sleep(0.02)      # CPU 快
        else:
            time.sleep(0.30)      # GPU 慢 15 倍
        return True

    real = video_core._run_extract
    real_detect = video_core.detect_hw_backends
    video_core._run_extract = fake_run_extract
    video_core.detect_hw_backends = lambda: (video_core.HW_BACKENDS[0],)
    try:
        faster, gpu_time = video_core.benchmark_extract_strategies(
            'x.mp4', 5.0)
    finally:
        video_core._run_extract = real
        video_core.detect_hw_backends = real_detect

    check('GPU 明显更慢 → 判定为「不划算」', faster is False,
          f"got faster={faster}")
    check('返回了 GPU 的耗时', gpu_time > 0, f"got={gpu_time}")


def test_benchmark_gpu_failure_counts_as_cpu() -> None:
    """GPU 那次跑不通 → 当作「CPU 快」(GPU 本来就没优势)。"""
    def fake_run_extract(path, seconds, out_path, backend):
        if backend is not None:
            return False       # GPU 失败
        return True

    real = video_core._run_extract
    real_detect = video_core.detect_hw_backends
    video_core._run_extract = fake_run_extract
    video_core.detect_hw_backends = lambda: (video_core.HW_BACKENDS[0],)
    try:
        faster, _ = video_core.benchmark_extract_strategies('x.mp4', 5.0)
    finally:
        video_core._run_extract = real
        video_core.detect_hw_backends = real_detect

    check('GPU 跑不通 → 判定为「不划算」', faster is False,
          f'got faster={faster}')


def test_worker_benchmarks_once_per_file() -> None:
    """worker 每个文件只测**一次** (不是每格都测)。"""
    import inspect as _inspect
    src = _inspect.getsource(video_qt._snapshot_worker)
    check('worker 调用了基准测试', 'benchmark_extract_strategies' in src,
          '缺这个 → 不会自动避开「GPU 反而更慢」的文件')
    check('worker 记了「已测过」的文件', "'measured'" in src,
          '缺这个 → 每个格子都测一遍, 白白慢一倍')


def test_benchmark_uses_worst_case_timestamp() -> None:
    """基准必须用**最靠后的**时间点测 (2026-11-30)。

    GPU 的耗时随目标位置**单调上升** (要从 0 解到目标), 而 CPU 基本不变。
    测靠前的时间点 → **低估** GPU 的代价 → 误判成「GPU 划算」→
    整轮都走 GPU → 用户看到「GPU 比 CPU 慢」。
    """
    import inspect as _inspect
    src = _inspect.getsource(video_core.benchmark_extract_strategies)
    check('基准支持传**一串**时间点', 'list' in src or 'tuple' in src,
          '只能传一个时间点 → 没法测最坏情况')
    check('基准取的是 **max** (最靠后)', 'max(' in src,
          '没取 max → 可能测了靠前的时间点 → 低估 GPU 代价')

    # 行为验证: 给一串, 看看用的是哪个
    used: list[float] = []

    def fake_run_extract(path, seconds, out_path, backend):
        used.append(seconds)
        return True

    real = video_core._run_extract
    real_detect = video_core.detect_hw_backends
    video_core._run_extract = fake_run_extract
    video_core.detect_hw_backends = lambda: (video_core.HW_BACKENDS[0],)
    try:
        video_core.benchmark_extract_strategies(
            'x.mp4', [1.0, 30.0, 12.0])
    finally:
        video_core._run_extract = real
        video_core.detect_hw_backends = real_detect

    check('测的是**最靠后**的那个时间点 (30.0)',
          used and all(abs(u - 30.0) < 0.001 for u in used),
          f"used={used}")


def main() -> int:
    orig_warning = QMessageBox.warning
    orig_critical = QMessageBox.critical
    orig_question = QMessageBox.question
    QMessageBox.warning = stub_msgbox('warning')
    QMessageBox.critical = stub_msgbox('critical')
    QMessageBox.question = stub_question
    try:
        test_backend_table()
        test_backend_filter_pairing()
        test_cpu_vf()
        test_detect_non_win32()
        test_detect_never_raises()
        test_detect_cached()
        test_extract_frame_backward_compatible()
        test_extract_frame_gpu_fallback()
        test_extract_frame_cpu_only()
        test_worker_backend_param()
        test_worker_gpu_fail_switches_to_cpu()
        test_worker_cpu_path_no_backend_kwarg()
        test_gpu_parallel_count()
        test_gpu_checkbox()
        test_status_shows_backend()
        test_gpu_checkbox_off_forces_cpu()
        test_gpu_uses_output_seek()
        test_gpu_error_is_reported()
        test_worker_reports_gpu_error()
        test_gpu_error_message_order()
        test_detect_does_not_use_bogus_hwdecoders()
        test_probe_returns_empty_on_unknown_option()
        test_benchmark_picks_the_faster_strategy()
        test_benchmark_gpu_failure_counts_as_cpu()
        test_worker_benchmarks_once_per_file()
        test_benchmark_uses_worst_case_timestamp()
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
