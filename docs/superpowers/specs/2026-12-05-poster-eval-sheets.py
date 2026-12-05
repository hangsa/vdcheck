#!/usr/bin/env python3
"""人物海报 · 评测素材的**候选预览图**生成器 (2026-12-05)。

给人看的东西: 每个片段跑一遍现有选片, 把候选帧拼成一张图 (带编号),
人只要看一眼说「第 1、3 张能用」就行 —— 不用拖时间轴、不用写文字。

用法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 \\
        docs/superpowers/specs/2026-12-05-poster-eval-sheets.py ~/vdcheck-eval/clips

产物:
    ~/vdcheck-eval/sheets/<片段名>.png      ← 看这个
    ~/vdcheck-eval/manifest.tsv            ← 草稿 (人来改)

⚠️ 这个脚本**不是断言脚本** (文件名没有 `-assertions`) → 不会被
   「跑一遍所有断言」的循环捡起来。
"""

from __future__ import annotations

import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))))

VIDEO_EXTS = ('.mp4', '.mov', '.mkv', '.avi', '.m4v', '.ts', '.webm', '.flv', '.wmv')


def grab_at(path: str, seconds: float):
    """抽一帧到内存 (缩略图用)。"""
    import cv2
    import numpy as np
    cmd = [os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        '..', '..', '..', 'ffmpeg')]
    from video_poster import ffmpeg_path
    cmd = [ffmpeg_path(), '-v', 'quiet', '-ss', f'{max(0.0, seconds):.3f}',
           '-i', path, '-frames:v', '1', '-vf', 'scale=480:-2',
           '-f', 'image2pipe', '-vcodec', 'mjpeg', '-']
    out = subprocess.run(cmd, capture_output=True, timeout=120).stdout
    if not out:
        return None
    return cv2.imdecode(np.frombuffer(out, np.uint8), cv2.IMREAD_COLOR)


def duration_of(path: str) -> float:
    p = subprocess.run(['ffprobe', '-v', 'quiet', '-print_format', 'json',
                        '-show_format', path], capture_output=True)
    try:
        import json
        return float(json.loads(p.stdout)['format']['duration'])
    except Exception:
        return 0.0


def build_sheet(video_poster, path: str, top: int = 8):
    """跑一遍选片, 取候选, 拼成预览图。返回 (图像, 候选列表)。"""
    import cv2
    import numpy as np

    dur = duration_of(path)
    cands, tracks, w, h = video_poster.analyze_video(
        path, sample_fps=1.0, duration_seconds=dur or None, max_candidates=20)

    # 候选按分排序, 但**跳过挨得太近的** (同一个人同一镜头) → 图上更有信息量
    picked = []
    for c in sorted(cands, key=lambda s: s.score, reverse=True):
        if len(picked) >= top:
            break
        if any(video_poster.frames_similar(c, p) for p in picked):
            continue
        picked.append(c)

    if not picked:
        return None, []

    cells = []
    for c in picked:
        img = grab_at(path, c.timestamp)
        if img is None:
            continue
        cells.append((c, img))
    if not cells:
        return None, []

    cw, ch = 480, 270
    cols = 4
    rows = (len(cells) + cols - 1) // cols
    sheet = np.full((rows * (ch + 26), cols * cw, 3), 24, np.uint8)
    for i, (c, img) in enumerate(cells):
        r, col = divmod(i, cols)
        y0, x0 = r * (ch + 26), col * cw
        img = cv2.resize(img, (cw - 4, ch - 4))
        sheet[y0 + 2:y0 + 2 + img.shape[0], x0 + 2:x0 + 2 + img.shape[1]] = img
        # 左上角编号 (画矩形 + 文字, 免得依赖字体)
        cv2.rectangle(sheet, (x0 + 4, y0 + 4), (x0 + 44, y0 + 36), (0, 0, 0), -1)
        cv2.putText(sheet, str(i + 1), (x0 + 14, y0 + 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2)
        cv2.putText(sheet, f'{c.timestamp:.1f}s  {c.score:.3f}',
                    (x0 + 4, y0 + ch + 18), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                    (200, 200, 200), 1)
    return sheet, picked


def main() -> int:
    import cv2

    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    flags = [a for a in sys.argv[1:] if a.startswith('--')]
    clips_dir = args[0] if args else os.path.expanduser('~/vdcheck-eval/clips')
    out_dir = os.path.expanduser('~/vdcheck-eval/sheets')
    manifest = os.path.expanduser('~/vdcheck-eval/manifest.tsv')
    top = 8
    for f in flags:
        if f.startswith('--top='):
            top = int(f.split('=')[1])
        if f.startswith('--out='):
            out_dir = os.path.expanduser(f.split('=')[1])
        if f.startswith('--manifest='):
            manifest = os.path.expanduser(f.split('=')[1])

    if not os.path.isdir(clips_dir):
        print(f'✗ 目录不存在: {clips_dir}')
        return 1
    os.makedirs(out_dir, exist_ok=True)

    try:
        import video_poster
    except ImportError as exc:
        print(f'✗ 导入 video_poster 失败: {exc}')
        return 1

    vids = sorted(f for f in os.listdir(clips_dir)
                  if f.lower().endswith(VIDEO_EXTS))
    if not vids:
        print(f'⚠ {clips_dir} 里没有视频文件')
        return 1

    rows = []
    for name in vids:
        path = os.path.join(clips_dir, name)
        print(f'… {name}', flush=True)
        try:
            sheet, picked = build_sheet(video_poster, path, top)
        except Exception as exc:                      # noqa: BLE001
            print(f'  ✗ {name}: {exc}')
            rows.append((name, 0, '', '失败: %s' % exc))
            continue
        if sheet is None:
            print(f'  ⚠ {name}: 没有候选帧 (可能就是「没有找到合适的人物画面」)')
            rows.append((name, 0, '', '没有候选帧'))
            continue
        stem = os.path.splitext(name)[0]
        out = os.path.join(out_dir, stem + '.png')
        cv2.imwrite(out, sheet)
        ts = ' '.join('%.1f' % c.timestamp for c in picked)
        print(f'  ✓ {len(picked)} 张候选 → {out}')
        rows.append((name, len(picked), ts, ''))

    manifest_dir = os.path.dirname(manifest)
    if manifest_dir:
        os.makedirs(manifest_dir, exist_ok=True)
    with open(manifest, 'w', encoding='utf-8') as f:
        f.write('# 人物海报评测清单 —— 每行一段素材\n')
        f.write('# path\tusable\tgood_start\tgood_end\treason\n')
        for name, n, ts, note in rows:
            path = os.path.join(clips_dir, name)
            if n == 0:
                f.write(f'{path}\t0\t-\t-\t{note or "没有候选帧"}\n')
            else:
                f.write(f'{path}\t1\t-\t-\t-\n')
    print(f'\n✓ 预览图在 {out_dir}')
    print(f'✓ 清单草稿在 {manifest} (good_start/good_end 待填)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
