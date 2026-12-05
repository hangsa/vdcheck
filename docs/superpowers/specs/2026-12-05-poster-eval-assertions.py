#!/usr/bin/env python3
"""人物海报 · 评测脚本 (2026-12-05) —— Phase 0 的核心产物。

对素材目录里的每段视频跑一遍**真实的产品路径**（选片 → 出图的那几帧）,
然后量:

**自动指标** (不需要人工标注)
  · 带字幕比例   —— 出图里有多少张带硬字幕 (字幕分 > 排除门槛)
  · 闭眼比例     —— 出图里有多少张主体闭着眼
  · 糊帧比例     —— 主体区域 Laplacian 方差低于阈值
  · 景别分布     —— 主体脸高占画面高 (特写 / 胸像 / 全身)
  · 平均耗时     —— 每段跑一遍要多久

**人工指标** (需要 manifest.tsv 里的标注)
  · Top-N 命中率 —— 出图落在人工标的「可用时间窗」里的比例

用法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 \\
        docs/superpowers/specs/2026-12-05-poster-eval-assertions.py \\
        --clips ~/vdcheck-eval/clips --manifest ~/vdcheck-eval/manifest.tsv \\
        --save-baseline ~/vdcheck-eval/baseline.json

对比上一次:
    ... --baseline ~/vdcheck-eval/baseline.json

⚠️ 这个脚本**不是断言脚本** (文件名没有 `-assertions` 结尾的规则: 见
   `CLAUDE.md` 的测试一节) —— 它是**评测报告**, 退出码永远是 0。
   真正的断言脚本是 `*-assertions.py`。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))))

VIDEO_EXTS = ('.mp4', '.mov', '.mkv', '.avi', '.m4v', '.ts', '.webm')

#: 判定「带字幕」的门槛 —— 与 `video_poster.SUBTITLE_EXCLUDE_LIMIT` 一致
SUBTITLE_LIMIT = 0.50

#: 判定「糊」的门槛 (960 画布上的 Laplacian 方差) —— 与 `sharpness_score`
#: 的满分线 300 对齐: 低于 300/3 = 100 就算偏糊
BLUR_LAPLACIAN = 100.0

#: 景别的分档 (脸高占画面高)
SHOT_CLOSEUP = 0.36
SHOT_WIDE = 0.08


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------

def duration_of(path: str) -> float:
    p = subprocess.run(['ffprobe', '-v', 'quiet', '-print_format', 'json',
                        '-show_format', path], capture_output=True)
    try:
        return float(json.loads(p.stdout)['format']['duration'])
    except Exception:
        return 0.0


def grab_at(path: str, seconds: float):
    """按时间戳抽**原分辨率**的一帧。"""
    import cv2
    import numpy as np
    from video_poster import ffmpeg_path
    cmd = [ffmpeg_path(), '-v', 'quiet', '-ss', f'{max(0.0, seconds):.3f}',
           '-i', path, '-frames:v', '1',
           '-f', 'image2pipe', '-vcodec', 'mjpeg', '-']
    out = subprocess.run(cmd, capture_output=True, timeout=120).stdout
    if not out:
        return None
    return cv2.imdecode(np.frombuffer(out, np.uint8), cv2.IMREAD_COLOR)


def select_output(video_poster, path: str, limit: int = 3,
                  exclusions: bool = True):
    """跑**真实的产品路径** → 出图的那几帧。

    ⚠️ `exclusions=True` = 界面上的默认状态 (「排除字幕」「排除闭眼」都勾上)。
       这是**产品真实输出**的样子, 评测必须量这个。

    ⚠️ 只在这里碰 `video_poster` 的 API —— 优化改了函数名/签名时,
    改这一个函数就行, 下面那些度量代码不用动。
    """
    dur = duration_of(path)
    kwargs = {}
    if exclusions:
        kwargs = {'exclude_subtitles': True, 'exclude_closed_eyes': True}
    cands, tracks, w, h = video_poster.analyze_video(
        path, sample_fps=1.0, duration_seconds=dur or None,
        max_candidates=50, **kwargs)
    # ⚠️ **不再重算分数** (2026-12-05): `analyze_video` 里已经带「出现时长」
    #    的加成分算过了, 这里再算一遍结果完全相同。
    return video_poster.select_best(cands, limit=limit)


def measure_frame(video_poster, path: str, timestamp: float,
                  jpeg: bytes | None = None) -> dict:
    """量一张出图的帧。

    ⚠️ **优先用 `jpeg`** (精筛阶段存下来的那一帧) —— 那才是**真正写到
    磁盘上**的那张图; 按时间戳重抽可能不是同一帧。
    """
    import cv2
    import numpy as np
    frame = None
    if jpeg:
        frame = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        frame = grab_at(path, timestamp)
    if frame is None:
        return {'ok': False}
    h, w = frame.shape[:2]

    # 指标在 960 画布上算 (跟流水线一致)
    import numpy as np
    img = frame
    if w > 960:
        img = cv2.resize(frame, (960, max(1, int(round(h * 960.0 / w)))))
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    sharp = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    sub = float(video_poster.subtitle_score(cv2, img))

    faces = video_poster.detect_faces(frame)
    out = {'ok': True, 'subtitle': sub, 'sharpness': sharp,
           'n_faces': len(faces)}
    if faces:
        subject = max(faces, key=lambda f: f.area)
        out['face_h_ratio'] = subject.h / float(h)
        out['shot'] = ('特写' if out['face_h_ratio'] >= SHOT_CLOSEUP
                       else '全身' if out['face_h_ratio'] < SHOT_WIDE else '胸像')
        eyes_closed = False
        if hasattr(video_poster, 'subject_eyes_closed'):
            eyes_closed = video_poster.subject_eyes_closed(cv2, frame, subject)
        else:
            eyes_closed = video_poster.frame_eyes_closed(cv2, frame, faces)
        out['eyes_closed'] = eyes_closed
        out['cleanliness'] = video_poster.clutter_score(
            float(video_poster.frame_metrics(cv2, frame, faces)[3]))
    else:
        out['face_h_ratio'] = 0.0
        out['shot'] = '无脸'
        out['eyes_closed'] = False
    return out


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def load_manifest(path):
    """读 manifest.tsv → {素材路径: (usable, good_start, good_end, reason)}"""
    if not path or not os.path.exists(path):
        return {}
    out = {}
    with open(path, encoding='utf-8') as f:
        for line in f:
            line = line.rstrip('\n')
            if not line.strip() or line.startswith('#'):
                continue
            parts = line.split('\t')
            if len(parts) < 5:
                continue
            p, usable, gs, ge, reason = parts[:5]
            try:
                gs_f = float(gs) if gs not in ('-', '') else None
                ge_f = float(ge) if ge not in ('-', '') else None
            except ValueError:
                gs_f = ge_f = None
            out[os.path.abspath(p)] = (usable.strip() == '1', gs_f, ge_f,
                                       reason.strip())
    return out


def main() -> int:
    args = sys.argv[1:]
    clips_dir = os.path.expanduser('~/vdcheck-eval/clips')
    manifest_path = os.path.expanduser('~/vdcheck-eval/manifest.tsv')
    baseline_path = None
    save_path = None
    exclusions = True
    i = 0
    while i < len(args):
        a = args[i]
        if a == '--clips' and i + 1 < len(args):
            clips_dir = os.path.abspath(args[i + 1]); i += 2
        elif a == '--manifest' and i + 1 < len(args):
            manifest_path = os.path.abspath(args[i + 1]); i += 2
        elif a == '--baseline' and i + 1 < len(args):
            baseline_path = args[i + 1]; i += 2
        elif a == '--save-baseline' and i + 1 < len(args):
            save_path = args[i + 1]; i += 2
        elif a == '--no-exclusions':
            exclusions = False; i += 1
        else:
            i += 1

    if not os.path.isdir(clips_dir):
        print(f'✗ 目录不存在: {clips_dir}')
        return 1

    import video_poster

    labels = load_manifest(manifest_path)
    vids = sorted(f for f in os.listdir(clips_dir)
                  if f.lower().endswith(VIDEO_EXTS))
    if not vids:
        print(f'⚠ {clips_dir} 里没有视频')
        return 1

    all_rows = []
    total_t = 0.0
    for name in vids:
        path = os.path.join(clips_dir, name)
        t0 = time.time()
        try:
            picked = select_output(video_poster, path, limit=3,
                                   exclusions=exclusions)
        except Exception as exc:                        # noqa: BLE001
            print(f'✗ {name}: {exc}')
            continue
        dt = time.time() - t0
        total_t += dt
        rows = []
        for fs in picked:
            m = measure_frame(video_poster, path, fs.timestamp,
                              getattr(fs, 'jpeg', None))
            m['timestamp'] = fs.timestamp
            m['score'] = fs.score
            rows.append(m)
        all_rows.append({'clip': name, 'seconds': dt, 'frames': rows})
        print(f'… {name}  {len(picked)} 张  {dt:.1f} 秒')

    # ---- 汇总 ----
    frames = [f for c in all_rows for f in c['frames']]
    n = len(frames)
    n_sub = sum(1 for f in frames if f.get('subtitle', 0) > SUBTITLE_LIMIT)
    n_closed = sum(1 for f in frames if f.get('eyes_closed'))
    n_blur = sum(1 for f in frames if f.get('sharpness', 999) < BLUR_LAPLACIAN)
    shots = {}
    for f in frames:
        shots[f.get('shot', '?')] = shots.get(f.get('shot', '?'), 0) + 1
    tie = sum(1 for c in all_rows for f in c['frames'] if f.get('score', 0) >= 0.999)
    cleans = [f.get('cleanliness', 0.0) for f in frames]
    n_dirty = sum(1 for c in cleans if c < 0.3)

    # 人工指标
    hit = tot = 0
    for c in all_rows:
        path = os.path.join(clips_dir, c['clip'])
        lab = labels.get(os.path.abspath(path))
        if not lab or lab[1] is None:
            continue
        usable, gs, ge, _reason = lab
        for f in c['frames']:
            if not usable:
                continue
            tot += 1
            if gs <= f['timestamp'] <= ge:
                hit += 1

    def pct(a, b):
        return (a / b * 100.0) if b else 0.0

    print('\n' + '=' * 62)
    print('人物海报 · 评测基线')
    print('=' * 62)
    print(f'素材 {len(all_rows)} 段 · 出图 {n} 张 · 平均 {total_t / max(1, len(all_rows)):.1f} 秒/段')
    print('-' * 62)
    print(f'带字幕比例   {n_sub}/{n} = {pct(n_sub, n):.0f}%   (门槛 {SUBTITLE_LIMIT})')
    if frames:
        subs = sorted(f.get('subtitle', 0) for f in frames)
        print(f'字幕分       ' + ' '.join('%.2f' % s for s in subs)
              + f'   (0.35 以上 = 肉眼多半有字: '
              + f'{sum(1 for s in subs if s > 0.35)}/{n})')
    print(f'闭眼比例     {n_closed}/{n} = {pct(n_closed, n):.0f}%')
    print(f'糊帧比例     {n_blur}/{n} = {pct(n_blur, n):.0f}%   (Laplacian < {BLUR_LAPLACIAN})')
    print(f'分数打满     {tie}/{n} = {pct(tie, n):.0f}%   ← clamp 吃掉了排序')
    if cleans:
        print('干净分       ' + ' '.join('%.2f' % c for c in sorted(cleans))
              + f'   (低于 0.3 = 背景很乱: {n_dirty}/{n})')
    print(f'景别分布     ' + '  '.join(f'{k} {v}' for k, v in sorted(shots.items())))
    if tot:
        print(f'Top-N 命中率 {hit}/{tot} = {pct(hit, tot):.0f}%   (人工标注)')
    else:
        print('Top-N 命中率 —  (manifest 里还没有 good_start/good_end)')
    print('=' * 62)

    result = {'clips': len(all_rows), 'frames': n,
              'avg_seconds': total_t / max(1, len(all_rows)),
              'subtitle_ratio': n_sub, 'closed_ratio': n_closed,
              'blur_ratio': n_blur, 'tied_ratio': tie,
              'shots': shots, 'human_hit': hit, 'human_total': tot,
              'detail': all_rows}

    if baseline_path and os.path.exists(baseline_path):
        with open(baseline_path, encoding='utf-8') as f:
            base = json.load(f)
        print('\n对比基线:')
        for key, label in (('subtitle_ratio', '带字幕'),
                            ('closed_ratio', '闭眼'),
                            ('blur_ratio', '糊帧'),
                            ('tied_ratio', '分数打满')):
            b = base.get(key, 0)
            now = result[key]
            delta = now - b
            arrow = '↓ 好' if delta < 0 else ('↑ 差' if delta > 0 else '=')
            print(f'  {label:<8} {b} → {now}  ({delta:+d}) {arrow}')

    if save_path:
        with open(save_path, 'w', encoding='utf-8') as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        print(f'\n✓ 基线已存: {save_path}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
