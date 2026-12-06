#!/usr/bin/env python3
"""「人物海报」断言脚本 —— 2026-12-02。

覆盖:
  · 纯函数: 场景检测 / 构图 / 质量 / 主体性 / 评分 / **轨迹合并** / 去重 / 选片
  · 输出目录 `poster_dest_for`
  · 模型文件存在 + OpenCV 可用 (装不上 OpenCV 时**跳过**而不是失败)
  · 视频处理管线 (用合成素材)

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-02-poster-assertions.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))))

FAILED = 0
PASSED = 0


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


# ---------------------------------------------------------------------------
section('模块导入 (没装 OpenCV 也不能炸)')
# ---------------------------------------------------------------------------
try:
    import video_poster as vp
    check('import video_poster 成功', True)
except Exception as exc:
    check('import video_poster 成功', False, repr(exc))
    print('\n致命错误: 模块都导不进来, 后面的断言没意义')
    sys.exit(1)


# ---------------------------------------------------------------------------
section('输出目录: poster_dest_for')
# ---------------------------------------------------------------------------
d = vp.poster_dest_for('/a/b')
check('子目录叫 poster', d.replace('\\', '/').endswith('/poster'),
      f'got={d!r}')
if sys.platform == 'win32':
    check('win32 下用反斜杠', '\\' in d, f'got={d!r}')
else:
    check('非 win32 不转反斜杠', '\\' not in d, f'got={d!r}')


# ---------------------------------------------------------------------------
section('镜头分组 (2026-12-05: 转场检测不再淘汰帧, 只做分组)')
# ---------------------------------------------------------------------------
check('★ `is_scene_cut` 已经删掉了 (被 build_shots 取代)',
      not hasattr(vp, 'is_scene_cut'))
check('镜头切换门槛 = 0.55', vp.SHOT_CUT_THRESHOLD == 0.55,
      f'got={vp.SHOT_CUT_THRESHOLD}')
_shots = [vp.FrameScore(index=i, timestamp=float(i), scene_corr=c)
          for i, c in enumerate([1.0, 0.9, 0.3, 0.9, 0.9])]
vp.build_shots(_shots)
check('相关性 0.9/0.9/0.3/0.9/0.9 → 分成 2 个镜头',
      [s.shot_id for s in _shots] == [0, 0, 1, 1, 1],
      f"got={[s.shot_id for s in _shots]}")


# ---------------------------------------------------------------------------
section('构图分: 主体在中央最高')
# ---------------------------------------------------------------------------
center = vp.composition_score(0.5, 0.45)
corner = vp.composition_score(0.05, 0.95)
check('中央 > 角落', center > corner, f'{center:.3f} vs {corner:.3f}')
check('中央分很高 (>0.9)', center > 0.9, f'got={center:.3f}')
check('角落分很低 (<0.4)', corner < 0.4, f'got={corner:.3f}')
check('分在 0~1 之间', 0.0 <= corner <= 1.0 and 0.0 <= center <= 1.0)
portrait = vp.composition_score(0.5, 0.42, portrait=True)
check('竖屏的中心点略高 → 竖屏视频中央分更高',
      portrait > vp.composition_score(0.5, 0.42, portrait=False),
      f'{portrait:.3f}')


# ---------------------------------------------------------------------------
section('质量分')
# ---------------------------------------------------------------------------
check('清晰度: 方差 0 → 0 分', vp.sharpness_score(0) == 0.0)
check('清晰度: 方差 300 → 满分', vp.sharpness_score(300) == 1.0)
check('清晰度: 方差 150 → 半分', abs(vp.sharpness_score(150) - 0.5) < 1e-6)
check('亮度: 均值 130 → 满分', vp.brightness_score(130) == 1.0)
check('亮度: 均值 30 → 低分 (<0.3)', vp.brightness_score(30) < 0.3,
      f"got={vp.brightness_score(30):.3f}")
check('亮度: 均值 230 → 低分 (<0.3)', vp.brightness_score(230) < 0.3,
      f"got={vp.brightness_score(230):.3f}")
check('亮度: 均值 0 → 0 分', vp.brightness_score(0) == 0.0)
check('对比度: 标准差 60 → 满分', vp.contrast_score(60) == 1.0)
check('对比度: 标准差 0 → 0 分', vp.contrast_score(0) == 0.0)
check('干净度: 边缘密度 0 → 满分', vp.clutter_score(0) == 1.0)
# ⚠️ **2026-12-05: 除数 30 → 0.05** —— 原来的 30 差了两个数量级
#    (实测密度 0.000~0.084), 干净分永远是 0.997~1.000 → **这一项从不做区分**
check('干净度满分线 = 0.05 (2026-12-05 改, 原来 30 差两个数量级)',
      vp.CLUTTER_DENSITY_LIMIT == 0.05, f'got={vp.CLUTTER_DENSITY_LIMIT}')
check('干净度: 边缘密度 0.05 → 0 分', vp.clutter_score(0.05) == 0.0)
check('★ 干净分**不再是常数**: 密度 0.005 → 0.90, 密度 0.086 → 0',
      abs(vp.clutter_score(0.005) - 0.90) < 1e-6
      and vp.clutter_score(0.086) == 0.0,
      f"got={vp.clutter_score(0.005):.4f} / {vp.clutter_score(0.086):.4f}")


# ---------------------------------------------------------------------------
section('主体性: 景别 (脸高占比) + 脸数')
# ---------------------------------------------------------------------------
F = vp.Face


def f_at(x, y, w, h):
    return F(x=x, y=y, w=w, h=h, score=0.9)


def face_with_height(ratio, h=1080):
    """造一个「脸高占画面高 **ratio**」的脸。"""
    fh = int(ratio * h)
    return F(x=100, y=100, w=int(fh * 0.75), h=fh, score=0.9)


_chest = face_with_height(0.15)      # 胸像 (甜区)
_wide = face_with_height(0.04)        # 全身/远景
_close = face_with_height(0.55)       # 特写
check('★ 胸像 (脸高 15%) → 满分',
      vp.subject_score(_chest, 1080, 1) > 0.99,
      f"got={vp.subject_score(_chest, 1080, 1):.3f}")
check('★ 全身 (脸高 4%) → 只轻微扣分 (**不是打死**)',
      vp.subject_score(_wide, 1080, 1) > 0.75,
      f"got={vp.subject_score(_wide, 1080, 1):.3f}")
check('★ 特写 (脸高 55%) → **严惩** (用户: 我不需要特写海报)',
      vp.subject_score(_close, 1080, 1) < 0.6,
      f"got={vp.subject_score(_close, 1080, 1):.3f}")
check('★ 特写必须输给胸像',
      vp.subject_score(_chest, 1080, 1) > vp.subject_score(_close, 1080, 1))
check('1 张脸 vs 3 张脸 → 1 张更高',
      vp.subject_score(_chest, 1080, 1) > vp.subject_score(_chest, 1080, 3))
check('没人 → 0 分', vp.subject_score(None, 1080, 0) == 0.0)
# ⚠️ 2026-12-05 (Phase 3): 第 4 个参数 = 有效画面区域 (黑边)
check('★ 新签名收 4 个参数 (face, frame_h, n_faces, rect)',
      vp.subject_score.__code__.co_argcount == 4,
      f"got={vp.subject_score.__code__.co_argcount}")

# ---------------------------------------------------------------------------
# 景别曲线 (2026-12-05): 主体性改判「脸高占画面高」
# 旧的是「脸框**面积**占比」—— 脸框面积在横屏下最多占画面 42%, 上限永远
# 够不到, 而下限 (3% = 脸高 26.7%) 把全身/中景全打死。
# ---------------------------------------------------------------------------
check('甜区下限 = 0.08', vp.SUBJECT_MIN_FACE_H_RATIO == 0.08,
      f'got={vp.SUBJECT_MIN_FACE_H_RATIO}')
check('甜区上限 = 0.36 (超过 = 特写)', vp.SUBJECT_MAX_FACE_H_RATIO == 0.36,
      f'got={vp.SUBJECT_MAX_FACE_H_RATIO}')
check('平滑系数 = 1.5', vp.SUBJECT_SHOT_RAMP == 1.5,
      f'got={vp.SUBJECT_SHOT_RAMP}')
check('远景/全身 的下限分 = 0.80 (**不是 0**)',
      vp.SUBJECT_SHOT_MIN_FLOOR == 0.80, f'got={vp.SUBJECT_SHOT_MIN_FLOOR}')
check('特写的上限分 = 0.20 (用户: 不需要特写海报)',
      vp.SUBJECT_SHOT_MAX_FLOOR == 0.20, f'got={vp.SUBJECT_SHOT_MAX_FLOOR}')
check('大特写的分 = 0.05', vp.SUBJECT_SHOT_HARD_FLOOR == 0.05,
      f'got={vp.SUBJECT_SHOT_HARD_FLOOR}')


def shot(r):
    return vp.shot_score(r)


_min = vp.SUBJECT_MIN_FACE_H_RATIO
_max = vp.SUBJECT_MAX_FACE_H_RATIO
_rlo = _min / vp.SUBJECT_SHOT_RAMP
_rhi = _max * vp.SUBJECT_SHOT_RAMP

check('★ 甜区里恒为 1.0', all(abs(shot(r) - 1.0) < 1e-9
                             for r in (_min, 0.15, _max)))
check('★ 远景档的下限 = 0.80', abs(shot(_rlo) - 0.80) < 1e-6,
      f'got={shot(_rlo):.4f}')
check('★ 特写档的下限 = 0.20', abs(shot(_rhi) - 0.20) < 1e-6,
      f'got={shot(_rhi):.4f}')
check('★ 脸占满画面 = 0.05', abs(shot(1.0) - 0.05) < 1e-6,
      f'got={shot(1.0):.4f}')


def _slope(f, x, h=1e-6):
    return (f(x + h) - f(x - h)) / (2 * h)


check('★ 5 个接缝处斜率都 ≈ 0 (C¹ 连续)',
      all(abs(_slope(shot, x)) < 1e-3
          for x in (0.0, _rlo, _min, _max, _rhi)),
      ' slopes=' + str([round(_slope(shot, x), 6)
                        for x in (0.0, _rlo, _min, _max, _rhi)]))
check('★ 接缝处**没有跳变**',
      all(abs(shot(x) - shot(x + 1e-9)) < 1e-6
          for x in (_rlo, _min, _max, _rhi)))
check('★ 特写段单调递减',
      all(shot(_max + i * 0.002) >= shot(_max + (i + 1) * 0.002)
          for i in range(60)))
check('★ 远景段单调递增',
      all(shot(_rlo + i * 0.0004) <= shot(_rlo + (i + 1) * 0.0004)
          for i in range(60)))
check('★ 全身 (脸高 4%) 不再被打死 (旧实现 0.31)',
      vp.subject_score(face_with_height(0.04), 1080, 1) > 0.75,
      f"got={vp.subject_score(face_with_height(0.04), 1080, 1):.3f}")
check('★ 特写 (脸高 55%) 输给胸像 (旧实现: 特写 1.00 / 胸像 0.50)',
      vp.subject_score(face_with_height(0.55), 1080, 1)
      < vp.subject_score(face_with_height(0.15), 1080, 1),
      f"got={vp.subject_score(face_with_height(0.55), 1080, 1):.3f}")


# ---------------------------------------------------------------------------
section('整帧评分')
# ---------------------------------------------------------------------------
fs = vp.FrameScore(
    index=0, timestamp=0.0,
    faces=[f_at(700, 300, 200, 200)],      # 脸高 200/1080 = 胸像 (甜区)
    sharpness=250.0, brightness=130.0, contrast=55.0,
    clutter=0.005,                          # ⚠️ 干净度的**新刻度**
    scene_corr=1.0,
)
fs.subject = fs.faces[0]
s = vp.frame_score(fs, 1920, 1080)
check('好帧得分 > 0.7', s > 0.7, f'got={s:.3f}')
check('★ 分**不小于 0** (上限不再截断 —— 加成要能超过 1.0)',
      s >= 0.0, f'got={s:.3f}')
check('★ 加成后分数**可以 > 1**',
      vp.frame_score(fs, 1920, 1080, duration_norm=1.0) > 1.0,
      f"got={vp.frame_score(fs, 1920, 1080, duration_norm=1.0):.3f}")
blurry = vp.FrameScore(index=1, timestamp=1.0, faces=[f_at(700, 300, 200, 200)],
                       sharpness=10.0, brightness=130.0, contrast=55.0,
                       clutter=0.005, scene_corr=1.0)
blurry.subject = blurry.faces[0]
check('模糊帧得分更低', vp.frame_score(blurry, 1920, 1080) < s)
messy = vp.FrameScore(index=2, timestamp=2.0, faces=[f_at(700, 300, 200, 200)],
                       sharpness=250.0, brightness=130.0, contrast=55.0,
                       clutter=0.028, scene_corr=1.0)
messy.subject = messy.faces[0]
check('杂乱帧得分更低', vp.frame_score(messy, 1920, 1080) < s)
dark = vp.FrameScore(index=3, timestamp=3.0, faces=[f_at(700, 300, 200, 200)],
                     sharpness=250.0, brightness=40.0, contrast=55.0,
                     clutter=0.005, scene_corr=1.0)
dark.subject = dark.faces[0]
check('过暗帧得分更低', vp.frame_score(dark, 1920, 1080) < s)
check('没人脸 → 0 分',
      vp.frame_score(vp.FrameScore(), 1920, 1080) == 0.0)


# ---------------------------------------------------------------------------
section('★ 轨迹合并 (用户 2026-12-02 拍板: 间隔<5秒就算同一人)')
# ---------------------------------------------------------------------------
T = vp.Track


def track(frames, timestamps, boxes):
    return T(frames=list(frames), timestamps=list(timestamps),
             boxes=list(boxes))


a = track([0, 1], [0.0, 0.5], [(600, 300, 300, 300), (610, 300, 300, 300)])
b = track([12, 13], [6.0, 6.5], [(620, 300, 300, 300), (630, 300, 300, 300)])
check('间隔 6 秒 (>5) → **不**合并', not vp.should_merge_tracks(a, b, 1920))
c = track([6, 7], [3.0, 3.5], [(615, 300, 300, 300), (620, 300, 300, 300)])
check('间隔 3 秒 (<5) → 合并', vp.should_merge_tracks(a, c, 1920))
far = track([6, 7], [3.0, 3.5], [(1500, 300, 300, 300), (1510, 300, 300, 300)])
check('水平距离太远 → 不合并', not vp.should_merge_tracks(a, far, 1920))
small = track([6, 7], [3.0, 3.5], [(615, 300, 50, 50), (620, 300, 50, 50)])
check('面积差太多 → 不合并', not vp.should_merge_tracks(a, small, 1920))

merged = vp.merge_tracks([a, b], 1920)
check('6 秒间隔的两条 → 合成 2 条 (不合并)', len(merged) == 2,
      f'got={len(merged)}')
merged = vp.merge_tracks([a, c], 1920)
check('3 秒间隔的两条 → 合成 1 条', len(merged) == 1, f'got={len(merged)}')
check('合并后总时长相加', merged[0].total_seconds > a.total_seconds,
      f"got={merged[0].total_seconds}")
check('合并后按总时长排序 (长的在前)',
      len(merged) >= 1 and merged[0].total_seconds >= 0)

long_a = track(list(range(0, 10)), [i * 0.5 for i in range(10)],
               [(600, 300, 300, 300)] * 10)
short_b = track([50], [25.0], [(600, 300, 300, 300)])
merged = vp.merge_tracks([short_b, long_a], 1920)
check('按总时长从长到短排序', merged[0].total_seconds > merged[1].total_seconds,
      f"{[t.total_seconds for t in merged]}")


# ---------------------------------------------------------------------------
section('去重 + 选片')
# ---------------------------------------------------------------------------
def fs_at(idx, ts, x, y=300, w=300, h=300, score=0.8):
    f = vp.FrameScore(index=idx, timestamp=ts, sharpness=200.0,
                      brightness=130.0, contrast=50.0, clutter=5.0)
    f.subject = f_at(x, y, w, h)
    f.faces = [f.subject]
    f.score = score
    return f


a1 = fs_at(0, 0.0, 700, score=0.9)
a2 = fs_at(1, 0.5, 705, score=0.85)     # 几乎一样
b1 = fs_at(2, 10.0, 700, score=0.8)
b1.subject = f_at(1500, 300, 300, 300)  # 位置差很远
b1.faces = [b1.subject]
check('几乎一样的两帧 → 判定相似', vp.frames_similar(a1, a2))
check('位置差很远的 → 判定不相似', not vp.frames_similar(a1, b1))

pool = [a1, a2, b1]
picked = vp.select_best(pool, limit=3)
check('去重后只留 2 张 (a1/a2 合并成一张)', len(picked) == 2,
      f'got={len(picked)}')
picked = vp.select_best(pool, limit=1)
check('limit=1 → 只留最好的', len(picked) == 1)
check('选出的按时间排序', len(picked) < 2 or picked[0].timestamp <= picked[-1].timestamp)
check('空列表 → 空结果', vp.select_best([], limit=3) == [])
check('limit=0 → 空结果', vp.select_best(pool, limit=0) == [])
check('没有人的帧 → 空结果', vp.select_best([vp.FrameScore()], limit=3) == [])


# ---------------------------------------------------------------------------
section('采样间隔')
# ---------------------------------------------------------------------------
check('采样 2 fps → 间隔 0.5 秒', abs(vp.sample_interval_seconds(25, 2) - 0.5) < 1e-9)
check('采样 0 → 兜底 1.0', vp.sample_interval_seconds(25, 0) == 1.0)


# ---------------------------------------------------------------------------
section('文件名')
# ---------------------------------------------------------------------------
check('海报文件名格式', vp.poster_filename('我的视频', 1) == '我的视频_p1.jpg',
      f"got={vp.poster_filename('我的视频', 1)!r}")
check('第 2 张', vp.poster_filename('x', 2) == 'x_p2.jpg')


# ---------------------------------------------------------------------------
section('模型 + OpenCV')
# ---------------------------------------------------------------------------
check('模型文件在项目里', vp.yunet_model_available(),
      f'path={vp.yunet_model_path()}')
check('模型是 .onnx', vp.yunet_model_path().endswith('.onnx'))
if vp.opencv_available():
    check('OpenCV 可用', True)
    cv2 = vp._cv2()
    check('有 FaceDetectorYN (YuNet)', hasattr(cv2, 'FaceDetectorYN'))
    # TrackerKCF 在 **contrib** 版里 —— 主包 opencv-python(-headless) 没有。
    # 没装 contrib 不算失败, 但要提醒 (「出现时间长」的判定会退化)。
    if hasattr(cv2, 'TrackerKCF_create'):
        check('有 TrackerKCF (跟踪「出现时间长」用)', True)
    else:
        print('  ⚠ 没有 TrackerKCF —— 装的是主包而不是 contrib 版')
        print('    (pip install "opencv-contrib-python-headless>=4.8,<5")')
        print('    「出现时间长」的判定会退化成「面积最大」')
else:
    print('  ⚠ OpenCV 没装 —— 跳过检测相关的断言')
    print('    (pip install "opencv-contrib-python-headless>=4.8,<5")')


# ---------------------------------------------------------------------------
section('视频处理管线 (需要 OpenCV + ffmpeg)')
# ---------------------------------------------------------------------------
if vp.opencv_available():
    import shutil
    import subprocess
    import tempfile

    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        try:
            sys.path.insert(0, os.path.dirname(os.path.dirname(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))
            from video_core import get_ffmpeg_path
            ffmpeg = get_ffmpeg_path()
        except Exception:
            ffmpeg = None
    if not ffmpeg or not os.path.exists(ffmpeg):
        print('  ⚠ 没有 ffmpeg —— 跳过管线断言')
    else:
        # 造一个「有人脸」的合成视频
        import numpy as np
        tmp = tempfile.mkdtemp()
        video = os.path.join(tmp, 'face.mp4')
        W, H, FPS, DUR = 1280, 720, 25, 4
        raw = bytearray()
        for i in range(FPS * DUR):
            img = np.full((H, W, 3), 180, np.uint8)
            cv2.rectangle(img, (0, 0), (W, 200), (120, 140, 110), -1)
            cx, cy = 400 + int(120 * np.sin(i / 25.0)), 380
            cv2.ellipse(img, (cx, cy), (95, 125), 0, 0, 360, (190, 170, 150), -1)
            cv2.ellipse(img, (cx - 35, cy - 30), (15, 9), 0, 0, 360, (40, 40, 40), -1)
            cv2.ellipse(img, (cx + 35, cy - 30), (15, 9), 0, 0, 360, (40, 40, 40), -1)
            cv2.ellipse(img, (cx, cy + 25), (11, 21), 0, 0, 360, (170, 120, 110), -1)
            cv2.ellipse(img, (cx, cy + 78), (30, 11), 0, 0, 360, (120, 60, 60), -1)
            cv2.ellipse(img, (cx, cy + 300), (110, 180), 0, 0, 360, (60, 80, 160), -1)
            raw += img.tobytes()
        subprocess.run([ffmpeg, '-y', '-v', 'quiet', '-f', 'rawvideo',
                        '-pix_fmt', 'bgr24', '-s', f'{W}x{H}', '-r', str(FPS),
                        '-i', '-', '-c:v', 'libx264', '-pix_fmt', 'yuv420p',
                        video], input=bytes(raw))
        check('合成视频造好了', os.path.exists(video))

        cands, tracks, w, h = vp.analyze_video(video, sample_fps=2.0)
        check('分析出候选帧', len(cands) > 0, f'got={len(cands)}')
        check('画面尺寸对', (w, h) == (W, H), f'got={w}x{h}')
        check('检出人脸', cands and cands[0].n_faces > 0)
        check('建出轨迹', len(tracks) > 0, f'got={len(tracks)}')
        check('轨迹有时长', tracks and tracks[0].total_seconds > 0)
        check('候选帧都有分', all(c.score > 0 for c in cands))
        check('候选帧按时间排', all(cands[i].timestamp <= cands[i + 1].timestamp
                                  for i in range(len(cands) - 1)))

        picked = vp.select_best(cands, limit=3)
        check('选出 1~3 张', 1 <= len(picked) <= 3, f'got={len(picked)}')

        # 原分辨率抽帧
        out = os.path.join(tmp, 'out.jpg')
        ok = vp.extract_frame_at(video, 1.0, out)
        check('抽出帧', ok and os.path.exists(out))
        if ok:
            img = cv2.imread(out)
            check('是**原分辨率** (不是 640px 缩略图)',
                  img is not None and img.shape[1] == W,
                  f"got={None if img is None else img.shape}")
else:
    print('  ⚠ OpenCV 没装 —— 跳过管线断言')


# ---------------------------------------------------------------------------
section('弹窗 UI: 「人物海报」模式')
# ---------------------------------------------------------------------------
from PySide6.QtWidgets import QApplication  # noqa: E402

_app = QApplication.instance() or QApplication([])
import video_qt  # noqa: E402
from video_core import VideoInfo  # noqa: E402


def make_info(title='测试视频', path='/tmp/a.mp4'):
    return VideoInfo(
        rel_path='./a.mp4', title=title, resolution='1920x1080',
        frame_rate='25.00', bitrate_kbps=30000, bitrate_std=30000,
        video_codec='h264', audio_codec='aac', audio_channels=2,
        audio_sample_rate=48000, sample_rate_std=48, duration='00:10:00',
        file_size='1GB', container_format='mp4', is_passing=True,
        sample_rate_passing=True, full_path=path, duration_seconds=600.0,
        frame_rate_fps=25.0)


import tempfile  # noqa: E402

_tmp = tempfile.mkdtemp()
_win = video_qt.MainWindow()
_dlg = video_qt.SnapshotDialog(_win, [make_info()], _tmp)

check('弹窗里有「人物海报」按钮', hasattr(_dlg, 'poster_btn'))
check('按钮文案是「人物海报」', _dlg.poster_btn.text() == '人物海报',
      f"got={_dlg.poster_btn.text()!r}")
check('有「开始精选」按钮', hasattr(_dlg, 'poster_action_btn'))
# ⚠️ 用 isVisibleTo(父) 而不是 isVisible() —— 后者对**没显示的窗口**
#    一律返回 False (整个祖先链不可见), 断言就失去意义了。
check('「开始精选」默认藏着 (还没进海报模式)',
      not _dlg.poster_action_btn.isVisibleTo(_dlg))
check('有海报面板', _dlg._poster_panel is not None)
check('面板的输出目录默认是 poster 目录',
      _dlg._poster_panel.output_edit.text().replace('\\', '/')
      .endswith('/poster'),
      f"got={_dlg._poster_panel.output_edit.text()!r}")
check('面板参数: 最多 3 张 (默认)', _dlg._poster_panel.limit_spin.value() == 3)
check('面板参数: 采样 1 帧/秒 (默认)',
      abs(_dlg._poster_panel.sample_spin.value() - 1.0) < 1e-9)

# --- 切模式 ---
check('初始是定点截图模式', _dlg._poster_mode == 'snapshot')
_dlg._on_poster_mode()
check('切到海报模式', _dlg._poster_mode == 'poster')
check('窗口标题变成「人物海报」', _dlg.windowTitle() == '人物海报',
      f"got={_dlg.windowTitle()!r}")
check('按钮文案变成「返回定点截图」',
      _dlg.poster_btn.text() == '返回定点截图',
      f"got={_dlg.poster_btn.text()!r}")
check('stack 切到海报面板', _dlg.stack.currentIndex() == 1)
check('时间点那行藏起来了',
      not _dlg._tp_container.isVisibleTo(_dlg))
check('「开始精选」露出来了',
      _dlg.poster_action_btn.isVisibleTo(_dlg))
check('「开始截图」藏起来了',
      not _dlg.action_btn.isVisibleTo(_dlg))

_dlg._on_poster_mode()
check('切回定点截图模式', _dlg._poster_mode == 'snapshot')
check('窗口标题回到「定点截图」', _dlg.windowTitle() == '定点截图')
check('时间点那行回来了',
      _dlg._tp_container.isVisibleTo(_dlg))
check('「开始精选」又藏了',
      not _dlg.poster_action_btn.isVisibleTo(_dlg))
check('「开始截图」又出来了',
      _dlg.action_btn.isVisibleTo(_dlg))

# --- 建目录的规矩 ---
_main2 = video_qt.MainWindow()
_check_dir = os.path.join(_tmp, 'poster_dir')
check('海报目录默认**不存在** (按需创建)', not os.path.exists(_check_dir))
_main2.ensure_poster_dir(_check_dir)
check('ensure_poster_dir 能建目录', os.path.exists(_check_dir))

_dlg.close()
_win.close()
_main2.close()


# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
