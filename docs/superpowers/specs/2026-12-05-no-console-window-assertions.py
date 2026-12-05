#!/usr/bin/env python3
"""**别让 ffmpeg 弹出控制台窗口** —— 断言 2026-12-05。

用户报告: 「人物海报」点「开始精选」之后, 弹出**一堆** ffmpeg.exe 的
命令行窗口。

**根因**: `video_poster.py` 起 ffmpeg 时**没藏控制台** —— 而 `video_core.py`
里的 ffprobe / 抽帧**藏了** (`STARTUPINFO` + `CREATE_NO_WINDOW`)。人物海报
一个视频要起**两次** ffmpeg:

| 什么时候 | 几次 | 谁起的 |
|---|---|---|
| 采样分析 (`iter_sampled_frames`) | 每个视频 1 次 | `subprocess.Popen` |
| 出图 (`extract_frame_at`) | 每张海报 1 次 | `subprocess.run` |

→ 10 个视频 × (1 + 3) = **40 个黑框**。

修法: 把「藏窗口」那段抽成 `video_core.no_window_kwargs()`, 两边都用。

⚠️ **只能在 Windows 上验** (macOS 上 `subprocess.STARTUPINFO` 根本不存在)
→ 所以这里用**假的 win32 环境**测那条分支, 加上**静态检查**(每一个
subprocess 调用都必须带上这个 helper) + **行为检查**(真的传下去了)。

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-05-no-console-window-assertions.py
"""

import ast
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))))

FAILED = 0
PASSED = 0

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))


def _src_of(func_name):
    """某个函数的源码 (给「它有没有用 helper」看)。"""
    import inspect
    return inspect.getsource(getattr(video_core, func_name))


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


import video_core  # noqa: E402

# ---------------------------------------------------------------------------
section('1. no_window_kwargs(): 非 Windows → 空')
# ---------------------------------------------------------------------------
kwargs = video_core.no_window_kwargs()
check('macOS/Linux 上返回空 dict (不抛异常)', kwargs == {},
      f'got={kwargs}')

# ---------------------------------------------------------------------------
section('2. no_window_kwargs(): 假的 win32 → 藏窗口')
# ---------------------------------------------------------------------------
# macOS 上 subprocess.STARTUPINFO / CREATE_NO_WINDOW **不存在** → 临时
# 造两个假的, 验那条分支的逻辑 (wShowWindow = SW_HIDE + CREATE_NO_WINDOW)
_fake_startup = []


class _FakeStartupInfo:
    def __init__(self):
        self.dwFlags = 0
        self.wShowWindow = None


_real_sys = video_core.sys
_sp_mod = sys.modules['subprocess']
_real_startupinfo = getattr(_sp_mod, 'STARTUPINFO', None)
_real_no_window = getattr(_sp_mod, 'CREATE_NO_WINDOW', None)
_real_showwindow = getattr(_sp_mod, 'STARTF_USESHOWWINDOW', None)


class _FakeSys:
    platform = 'win32'


try:
    _sp_mod.STARTUPINFO = _FakeStartupInfo
    _sp_mod.CREATE_NO_WINDOW = 0x08000000
    _sp_mod.STARTF_USESHOWWINDOW = 1
    video_core.sys = _FakeSys
    win_kwargs = video_core.no_window_kwargs()
finally:
    video_core.sys = _real_sys
    for name, real in (('STARTUPINFO', _real_startupinfo),
                       ('CREATE_NO_WINDOW', _real_no_window),
                       ('STARTF_USESHOWWINDOW', _real_showwindow)):
        if real is None:
            delattr(_sp_mod, name)
        else:
            setattr(_sp_mod, name, real)

check('win32 上带 startupinfo', 'startupinfo' in win_kwargs,
      f'got={list(win_kwargs)}')
check('win32 上带 creationflags', 'creationflags' in win_kwargs,
      f'got={list(win_kwargs)}')
check('creationflags = CREATE_NO_WINDOW',
      win_kwargs.get('creationflags') == 0x08000000,
      f"got={win_kwargs.get('creationflags')}")
_si = win_kwargs.get('startupinfo')
check('startupinfo.wShowWindow = SW_HIDE (0)',
      _si is not None and _si.wShowWindow == 0,
      f"got={None if _si is None else _si.wShowWindow}")
check('startupinfo.dwFlags 带 STARTF_USESHOWWINDOW (1)',
      _si is not None and (_si.dwFlags & 1) == 1,
      f"got={None if _si is None else _si.dwFlags}")

# ---------------------------------------------------------------------------
section('3. 静态检查: 每个 subprocess 调用都带了 helper')
# ---------------------------------------------------------------------------
# 「以后有人新写一个 ffmpeg 调用又忘了藏窗口」—— 这条断言盯着。
def _is_helper(value):
    """这个 `**xxx` 是不是 `no_window_kwargs()`。

    写法有两种都算过: `**no_window_kwargs()` (直接展开) 和
    `**kwargs` (kwargs 里 update 过 helper) —— 但**统一成第一种**,
    这条断言才好盯。
    """
    if isinstance(value, ast.Call):
        return (isinstance(value.func, ast.Name)
                and value.func.id == 'no_window_kwargs')
    return False


SRC_FILES = ('video_core.py', 'video_poster.py', 'video_qt.py')
for fname in SRC_FILES:
    path = os.path.join(ROOT, fname)
    with open(path, 'r', encoding='utf-8') as fh:
        tree = ast.parse(fh.read(), filename=path)
    calls = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute)
                and func.attr in ('run', 'Popen')):
            continue
        if not (isinstance(func.value, ast.Name)
                and func.value.id == 'subprocess'):
            continue
        has_helper = any(kw.arg is None and _is_helper(kw.value)
                         for kw in node.keywords)
        calls.append((node.lineno, has_helper))
    check(f'{fname}: 有 subprocess 调用', bool(calls) or fname == 'video_qt.py',
          '一个都没有 (是不是改名了?)')
    bad = [ln for ln, ok in calls if not ok]
    check(f'{fname}: 每个 subprocess 调用都带 **no_window_kwargs()',
          not bad, f'漏了的行号: {bad}')

# ---------------------------------------------------------------------------
section('4. 行为检查: 人物海报的两个调用点真把 kwargs 传下去了')
# ---------------------------------------------------------------------------
import subprocess as _sp  # noqa: E402
import video_poster as vp  # noqa: E402

_marker = {'__marker__': 'no_window'}
_real_helper = video_core.no_window_kwargs
_real_run = _sp.run
_real_popen = _sp.Popen
seen = {}


def _fake_run(cmd, **kw):
    seen['run'] = kw
    raise RuntimeError('__stop__')


def _fake_popen(cmd, **kw):
    seen['popen'] = kw
    raise RuntimeError('__stop__')


try:
    video_core.no_window_kwargs = lambda: dict(_marker)
    _sp.run = _fake_run
    _sp.Popen = _fake_popen

    # --- 采样 (`iter_sampled_frames`) ---
    try:
        next(vp.iter_sampled_frames('/tmp/whatever.mp4'))
    except RuntimeError as e:
        if '__stop__' not in str(e):
            raise
    check('采样: subprocess.Popen 带上了 helper 的参数',
          seen.get('popen', {}).get('__marker__') == 'no_window',
          f"got={seen.get('popen')}")

    # --- 出图 (`extract_frame_at`) ---
    seen.clear()
    try:
        vp.extract_frame_at('/tmp/whatever.mp4', 1.0, '/tmp/out.png')
    except RuntimeError as e:
        if '__stop__' not in str(e):
            raise
    check('出图: subprocess.run 带上了 helper 的参数',
          seen.get('run', {}).get('__marker__') == 'no_window',
          f"got={seen.get('run')}")
finally:
    video_core.no_window_kwargs = _real_helper
    _sp.run = _real_run
    _sp.Popen = _real_popen

# ---------------------------------------------------------------------------
section('5. 定点截图那边本来就没这个问题 (别改坏)')
# ---------------------------------------------------------------------------
check('video_core.run_ffprobe 用了 helper',
      'no_window_kwargs' in _src_of('run_ffprobe'),
      'run_ffprobe 没藏窗口')
check('video_core 的抽帧用了 helper',
      'no_window_kwargs' in _src_of('_run_extract'),
      '抽帧没藏窗口')


# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
