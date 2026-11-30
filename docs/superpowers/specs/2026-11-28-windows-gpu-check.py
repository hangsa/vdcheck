"""Windows 实机验证脚本 —— GPU 硬件解码 (2026-11-28)。

在 **Windows** 上跑这个脚本, 逐条核对 GPU 路径是不是真的работает。

macOS 上跑不了 (那边的 ffmpeg 没编硬件解码器) —— 所以这份清单是
**专门给 Windows 用的**。

跑法 (在项目根目录):
    python docs/superpowers/specs/2026-11-28-windows-gpu-check.py

退出码 0 = 全部通过; 非 0 = 有失败 (每条都写清楚了怎么办)。
"""
import os
import subprocess
import sys
import tempfile
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(_HERE)))
sys.path.insert(0, _ROOT)

_failures: list[str] = []
_tmpdirs: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    mark = "✓" if condition else "✗"
    line = f"  {mark} {name}" + (f" — {detail}" if detail else "")
    print(line)
    if not condition:
        _failures.append(name)


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def mkdtemp(prefix: str = 'vdcheck_win_') -> str:
    path = tempfile.mkdtemp(prefix=prefix)
    _tmpdirs.append(path)
    return path


def cleanup_tmpdirs() -> None:
    import shutil
    for path in _tmpdirs:
        shutil.rmtree(path, ignore_errors=True)
    _tmpdirs.clear()


def run(args: list[str], timeout: int = 120) -> tuple[int, str]:
    try:
        result = subprocess.run(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, f'调用失败: {e}'
    return result.returncode, result.stdout.decode('utf-8', errors='replace')


def main() -> int:
    import video_core

    ffmpeg = video_core.get_ffmpeg_path()
    print(f"ffmpeg 路径: {ffmpeg}")
    print(f"是否打包环境: {getattr(sys, 'frozen', False)}")

    # ---- 1. 探测 ----
    section('1. 硬件解码能力探测')
    hwaccels = video_core._probe_ffmpeg_support('-hwaccels')
    hwdecoders = video_core._probe_ffmpeg_support('-hwdecoders')
    print(f"  -hwaccels 输出:\n{hwaccels.strip()}\n")
    print(f"  -hwdecoders 输出:\n{hwdecoders.strip()}\n")

    check('ffmpeg 存在且能跑', os.path.exists(ffmpeg), f"path={ffmpeg}")
    check('-hwaccels 列出 d3d11va', 'd3d11va' in hwaccels,
          f"got={hwaccels.strip()!r}")
    check('-hwdecoders **非空** (有硬件解码器)',
          bool(hwdecoders.strip()),
          '空 → 这个 ffmpeg 没编硬解 (BtbN 静态版应该有)')

    backends = video_core.detect_hw_backends()
    print(f"  detect_hw_backends() → {backends}")
    check('探测到至少一个后端', len(backends) > 0,
          '空 → 探测逻辑或 ffmpeg 有问题')

    # ---- 2. 造测试素材 ----
    section('2. 造测试素材')
    src = os.path.join(mkdtemp(), 'src.mp4')
    rc, out = run([ffmpeg, '-y', '-f', 'lavfi',
                   '-i', 'testsrc=duration=10:size=1920x1080:rate=25',
                   '-pix_fmt', 'yuv420p', '-c:v', 'libx264',
                   '-g', '250', '-b:v', '8M', src])
    check('造出 1080p H.264 测试文件', rc == 0 and os.path.exists(src),
          out[-300:])
    if not os.path.exists(src):
        print("\n没有测试素材, 后面几条测不了。")
        return report()

    # ---- 3. CPU 路径 ----
    section('3. CPU 路径 (基准)')
    cpu_png = os.path.join(mkdtemp(), 'cpu.png')
    t0 = time.time()
    ok = video_core.extract_frame(src, 5.0, cpu_png)
    cpu_time = time.time() - t0
    check('CPU 路径出图', ok and os.path.exists(cpu_png),
          f"got={ok}")
    print(f"  CPU 耗时: {cpu_time * 1000:.0f} ms")

    # ---- 4. GPU 路径 ----
    section('4. GPU 路径 (逐个后端试)')
    if not backends:
        print("  (没有可用后端, 跳过)")
        return report()

    gpu_png = os.path.join(mkdtemp(), 'gpu.png')
    backend = backends[0]
    t0 = time.time()
    ok = video_core.extract_frame(src, 5.0, gpu_png, backend=backend)
    gpu_time = time.time() - t0
    check(f'GPU 路径 ({backend.name}) 出图', ok and os.path.exists(gpu_png),
          f"got={ok}")
    print(f"  GPU 耗时: {gpu_time * 1000:.0f} ms "
          f"(CPU {cpu_time * 1000:.0f} ms, "
          f"加速 {cpu_time / gpu_time if gpu_time else 0:.2f}×)")
    if not ok:
        # **这才是要查的** —— GPU 失败的原因 (CPU 回退会覆盖
        # LAST_EXTRACT_ERROR, 所以这里必须看 LAST_GPU_ERROR)
        print("\n  ❌ GPU 路径失败 —— 原因如下:\n")
        print(video_core.LAST_GPU_ERROR or '  (没有记录到错误信息)')
        print()

    # ---- 4b. 抽帧时间点对不对 ----
    section('4b. 抽出来的帧是不是**目标时间点**那一帧')
    # 输出 seek (GPU) vs 输入 seek (CPU) 可能落在不同帧上 ——
    # 抽帧要的是**精确的那一帧**, 所以这个必须核对。
    for label, secs in (('5 秒', 5.0), ('8.4 秒', 8.4)):
        c = os.path.join(mkdtemp(), 'c.png')
        g = os.path.join(mkdtemp(), 'g.png')
        rc_c, _ = run([ffmpeg, '-y', '-ss', f'{secs}', '-i', src,
                       '-frames:v', '1', '-vf', 'scale=640:-1',
                       '-c:v', 'png', c])
        okg = video_core.extract_frame(src, secs, g, backend=backend)
        same = False
        if rc_c == 0 and okg and os.path.exists(c) and os.path.exists(g):
            dc = open(c, 'rb').read()
            dg = open(g, 'rb').read()
            same = dc == dg
        check(f'{label} 的 GPU 帧与 CPU 帧**逐字节一致**', same,
              '不一致 → seek 落点有问题 (抽到的不是同一帧)')

    # ---- 5. 像素一致 ----
    section('5. GPU 与 CPU 的画面一致吗')
    try:
        from PIL import Image  # 没装就用 ffmpeg 自己比
        have_pil = True
    except ImportError:
        have_pil = False
    if have_pil:
        try:
            a = Image.open(cpu_png).convert('RGB')
            b = Image.open(gpu_png).convert('RGB')
            check('两张图尺寸相同', a.size == b.size,
                  f"{a.size} vs {b.size}")
            diff = sum(abs(x - y) for pa, pb in zip(a.getdata(), b.getdata())
                       for x, y in zip(pa, pb))
            check('逐像素完全一致 (差值为 0)', diff == 0, f"总差值={diff}")
        except Exception as e:  # noqa: BLE001
            check('比对像素', False, f'{type(e).__name__}: {e}')
    else:
        # 用 ffmpeg 的 PSNR 比
        rc2, out2 = run([ffmpeg, '-i', cpu_png, '-i', gpu_png,
                         '-lavfi', 'psnr', '-f', 'null', '-'])
        psnr = ''
        for line in out2.splitlines():
            if 'PSNR' in line:
                psnr = line.strip()
        check('用 PSNR 比对 (装 Pillow 可得逐像素差值)', rc2 == 0,
              psnr or out2[-200:])
        print(f"  {psnr}")

    # ---- 6. 不支持硬解的文件 → 回退 ----
    section('6. 不支持硬解的文件 (444p) → 应回退 CPU 且仍出图')
    yuv444 = os.path.join(mkdtemp(), 'yuv444.mp4')
    rc3, out3 = run([ffmpeg, '-y', '-f', 'lavfi',
                     '-i', 'testsrc=duration=5:size=1280x720:rate=25',
                     '-pix_fmt', 'yuv444p', '-c:v', 'libx264', yuv444])
    if rc3 != 0 or not os.path.exists(yuv444):
        print('  (这个 ffmpeg 编不出 444p, 跳过)')
    else:
        p = os.path.join(mkdtemp(), '444.png')
        ok = video_core.extract_frame(yuv444, 2.0, p, backend=backend)
        check('444p 文件走 GPU 后端 → 回退成功出图',
              ok and os.path.exists(p), f"got={ok}")

    # ---- 7. 速度 ----
    section('7. 速度 (这个短 GOP 素材差距不大, 看长 GOP 的)')
    longgop = os.path.join(mkdtemp(), 'longgop.mp4')
    rc4, out4 = run([ffmpeg, '-y', '-f', 'lavfi',
                     '-i', 'testsrc=duration=30:size=1920x1080:rate=25',
                     '-pix_fmt', 'yuv420p', '-c:v', 'libx264',
                     '-g', '750', '-b:v', '8M', longgop])
    if rc4 == 0 and os.path.exists(longgop):
        c = os.path.join(mkdtemp(), 'c2.png')
        g = os.path.join(mkdtemp(), 'g2.png')
        t0 = time.time()
        video_core.extract_frame(longgop, 15.0, c)
        tc = time.time() - t0
        t0 = time.time()
        video_core.extract_frame(longgop, 15.0, g, backend=backend)
        tg = time.time() - t0
        print(f"  长 GOP (750 帧): CPU {tc * 1000:.0f} ms, "
              f"GPU {tg * 1000:.0f} ms, 加速 {tc / tg if tg else 0:.2f}×")
        check('GPU 至少不比 CPU 慢', tg <= tc * 1.2,
              f"CPU={tc * 1000:.0f}ms GPU={tg * 1000:.0f}ms")
    else:
        print('  (造不出长 GOP 素材, 跳过)')

    return report()


def report() -> int:
    cleanup_tmpdirs()
    print()
    if _failures:
        print(f"✗ {len(_failures)} 条没过:")
        for name in _failures:
            print(f"    - {name}")
        return 1
    print("✓ 全部通过 —— GPU 路径在 Windows 上工作正常")
    return 0


if __name__ == '__main__':
    sys.exit(main())
