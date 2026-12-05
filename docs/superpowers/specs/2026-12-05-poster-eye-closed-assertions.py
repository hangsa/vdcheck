#!/usr/bin/env python3
"""「人物海报」的**闭眼**判断 —— 断言 2026-12-05。

画面里的人**全都**闭着眼 → 不符合出图要求 (闭着眼的画面当海报像睡着了)。

**怎么判**: YuNet 除了脸框还给 5 个关键点 (右眼/左眼/鼻/两个嘴角) ——
以前被扔掉了, 现在留着。拿眼睛关键点去**原图**上裁一小块, 找「离关键点
最近的暗块」:

- 睁眼 → 虹膜是一块**竖着的**暗色 → 暗块高
- 闭眼 → 只有一条**横的**睫毛线 → 暗块矮
- 睁度 = 暗块高 / 脸高 → **与分辨率无关**

实测 (真实素材): 睁眼 0.049~0.094, 闭眼 0.007~0.033 → 阈值 0.04。

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-05-poster-eye-closed-assertions.py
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


import video_poster as vp  # noqa: E402

try:
    import cv2  # noqa: E402
    import numpy as np  # noqa: E402
    HAVE_CV2 = True
except ImportError:
    HAVE_CV2 = False
    print('  ⚠ 没装 OpenCV —— 跳过需要素材的断言')

# ---------------------------------------------------------------------------
section('1. 常量')
# ---------------------------------------------------------------------------
check('闭眼阈值 = 0.04', vp.EYE_CLOSED_THRESHOLD == 0.04,
      f'got={vp.EYE_CLOSED_THRESHOLD}')
check('眼区宽 = 脸宽的 30%', vp.EYE_CROP_W_FRAC == 0.30,
      f'got={vp.EYE_CROP_W_FRAC}')
check('眼区高 = 脸高的 16%', vp.EYE_CROP_H_FRAC == 0.16,
      f'got={vp.EYE_CROP_H_FRAC}')

if not HAVE_CV2:
    print('\n  ⚠ 跳过')
    print(f'\n{"=" * 60}')
    print(f'⚠ 部分跳过 ({PASSED} 条通过)')
    sys.exit(1 if FAILED else 0)

SKIN = (190, 170, 150)
BOX = (380, 150, 200, 200)          # x, y, w, h
R_EYE = (440.0, 210.0)
L_EYE = (520.0, 210.0)


def make_img(right='open', left='open', w=960, h=540):
    """一张脸: 肤色底 + 两块暗色 (睁=竖着的块, 闭=横着的细线)。"""
    img = np.full((h, w, 3), 120, np.uint8)
    cv2.ellipse(img, (BOX[0] + BOX[2] // 2, BOX[1] + BOX[3] // 2),
                (BOX[2] // 2, BOX[3] // 2), 0, 0, 360, SKIN, -1)
    for (ex, ey), st in ((R_EYE, right), (L_EYE, left)):
        ex, ey = int(ex), int(ey)
        if st == 'open':
            cv2.rectangle(img, (ex - 15, ey - 7), (ex + 15, ey + 7),
                          (40, 40, 40), -1)
        else:
            cv2.rectangle(img, (ex - 15, ey - 1), (ex + 15, ey + 1),
                          (40, 40, 40), -1)
    return img


def make_face(right_eye=R_EYE, left_eye=L_EYE, with_landmarks=True):
    """一张脸 (带关键点) —— 关键点就是眼睛的位置。"""
    lms = None
    if with_landmarks:
        lms = (right_eye, left_eye, (BOX[0] + BOX[2] // 2, BOX[1] + 130),
               (BOX[0] + 60, BOX[1] + 170), (BOX[0] + 140, BOX[1] + 170))
    return vp.Face(x=BOX[0], y=BOX[1], w=BOX[2], h=BOX[3], score=0.9,
                   landmarks=lms)


# ---------------------------------------------------------------------------
section('2. 睁度: 睁眼 vs 闭眼')
# ---------------------------------------------------------------------------
img_open = make_img('open', 'open')
img_closed = make_img('closed', 'closed')
face = make_face()

o_r = vp.eye_openness(cv2, img_open, face, R_EYE)
o_l = vp.eye_openness(cv2, img_open, face, L_EYE)
c_r = vp.eye_openness(cv2, img_closed, face, R_EYE)
c_l = vp.eye_openness(cv2, img_closed, face, L_EYE)

check('睁眼 → 睁度高于阈值', o_r > vp.EYE_CLOSED_THRESHOLD,
      f'got={o_r:.4f}')
check('闭眼 → 睁度低于阈值', c_r < vp.EYE_CLOSED_THRESHOLD,
      f'got={c_r:.4f}')
# 画的暗块是 ey-7 ~ ey+7 → 15 行高
check('睁度是**暗块高 / 脸高** (与分辨率无关)',
      abs(o_r - 15 / 200.0) < 1e-6, f'got={o_r:.4f}')
check('睁眼的睁度明显大于闭眼', o_r > c_r * 2, f'{o_r:.4f} vs {c_r:.4f}')

# ---------------------------------------------------------------------------
section('3. 一张脸: 两只都闭才算')
# ---------------------------------------------------------------------------
check('两只都睁 → 不算闭眼', not vp.face_eyes_closed(cv2, img_open, face))
check('两只都闭 → 算闭眼', vp.face_eyes_closed(cv2, img_closed, face))
_mixed = make_img('open', 'closed')
check('★ 闭一只 → **不算** (另一只还睁着)',
      not vp.face_eyes_closed(cv2, _mixed, face))
check('没关键点 → 判不出来 → 不算闭眼',
      not vp.face_eyes_closed(cv2, img_closed, make_face(with_landmarks=False)))

# ---------------------------------------------------------------------------
section('4. 一帧: 所有人都闭才算')
# ---------------------------------------------------------------------------
# ⚠️ **2026-12-05 改判主体脸**: 原来是 `all(faces)` —— 「主角闭眼 + 路人
#    睁眼」的帧会被放行。现在判**主体那张脸** (面积最大的那张)。
check('主体闭着眼 → 算闭眼',
      vp.subject_eyes_closed(cv2, img_closed, make_face()))
check('主体睁着眼 → 不算闭眼',
      not vp.subject_eyes_closed(cv2, img_open, make_face()))
# ★ 主角闭眼 + 路人睁眼 → **算闭眼** (旧规则会放行!)
def _two_faces():
    """一大一小两张脸: 大脸**闭眼** (主角), 小脸**睁眼** (路人)。"""
    img = np.full((540, 960, 3), 120, np.uint8)
    cv2.ellipse(img, (BOX[0] + BOX[2] // 2, BOX[1] + BOX[3] // 2),
                (BOX[2] // 2, BOX[3] // 2), 0, 0, 360, SKIN, -1)
    for (ex, ey) in (R_EYE, L_EYE):        # 主角: 闭眼 (横的细线)
        ex, ey = int(ex), int(ey)
        cv2.rectangle(img, (ex - 15, ey - 1), (ex + 15, ey + 1), (40, 40, 40), -1)
    # 路人: 小脸, 睁眼 (竖着的块)
    lb = (60, 320, 100, 100)
    cv2.ellipse(img, (lb[0] + lb[2] // 2, lb[1] + lb[3] // 2),
                (lb[2] // 2, lb[3] // 2), 0, 0, 360, SKIN, -1)
    le = (lb[0] + 38, lb[1] + 42)
    cv2.rectangle(img, (le[0] - 5, le[1] - 5), (le[0] + 5, le[1] + 5), (40, 40, 40), -1)
    return img, lb, le


_two_img, _lb, _le = _two_faces()
_subject_closed = vp.Face(x=BOX[0], y=BOX[1], w=BOX[2], h=BOX[3], score=0.9,
                          landmarks=(R_EYE, L_EYE, (BOX[0] + 100, BOX[1] + 130),
                                     (BOX[0] + 60, BOX[1] + 170),
                                     (BOX[0] + 140, BOX[1] + 170)))
_passby_open = vp.Face(x=_lb[0], y=_lb[1], w=_lb[2], h=_lb[3], score=0.7,
                        landmarks=(_le, (_le[0] + 28, _le[1]), (_le[0] + 14, _le[1] + 22),
                                   (_le[0] - 10, _le[1] + 34),
                                   (_le[0] + 36, _le[1] + 34)))
check('★ 主角闭眼 + 路人睁眼 → 算闭眼 (旧规则会放行)',
      vp.subject_eyes_closed(cv2, _two_img, _subject_closed))
check('(旧规则: 同一帧里有人睁着眼 → 放行 —— 这就是漏网的原因)',
      not vp.frame_eyes_closed(cv2, _two_img, [_subject_closed, _passby_open]))
check('★ 路人的脸**读得出**睁度 (不是 None)',
      vp.eye_openness(cv2, _two_img, _passby_open, _passby_open.right_eye) is not None)
# 旧的 `frame_eyes_closed` 保留 (外部可能还在用), 但流水线里已经不用了
check('(旧函数仍在) 两张都闭 → 算闭眼',
      vp.frame_eyes_closed(cv2, img_closed, [make_face(), make_face()]))
check('(旧函数仍在) 只要有一张脸睁着 → 不算闭眼',
      not vp.frame_eyes_closed(cv2, _mixed, [make_face(), make_face()]))
check('没人脸 → 不算闭眼', not vp.frame_eyes_closed(cv2, img_closed, []))

# ---------------------------------------------------------------------------
section('5. 排除 + 兜底')
# ---------------------------------------------------------------------------


def mk(idx, closed):
    f = vp.FrameScore(index=idx, timestamp=0.0)
    f.eyes_closed = closed
    f.subject = vp.Face(x=10, y=10, w=10, h=10, score=1.0)
    return f


frames = [mk(0, False), mk(1, True), mk(2, True)]
kept = vp.exclude_closed_eye_frames(frames)
check('闭眼的帧被踢掉', [f.index for f in kept] == [0],
      f'got={[f.index for f in kept]}')
check('★ 全是闭眼 → **退回全部** (不能一颗都不剩)',
      len(vp.exclude_closed_eye_frames([mk(0, True), mk(1, True)])) == 2,
      f"got={len(vp.exclude_closed_eye_frames([mk(0, True), mk(1, True)]))}")
check('没有闭眼的 → 原样返回',
      len(vp.exclude_closed_eye_frames([mk(0, False), mk(1, False)])) == 2)

# ---------------------------------------------------------------------------
section('6. YuNet 的关键点现在留下来了')
# ---------------------------------------------------------------------------
# 合成一张**能检出**的脸 (几何与已验证的那套一致)
_img = np.full((720, 1280, 3), 180, np.uint8)


def _e(cx_, cy_, a, b, color):
    cv2.ellipse(_img, (int(cx_), int(cy_)), (max(2, int(a)), max(2, int(b))),
                0, 0, 360, color, -1)


_e(640, 180, 95, 125, (190, 170, 150))
_e(605, 150, 15, 9, (40, 40, 40))
_e(675, 150, 15, 9, (40, 40, 40))
_e(640, 210, 11, 21, (170, 120, 110))
_e(640, 258, 30, 11, (120, 60, 60))
_e(640, 480, 110, 180, (60, 80, 160))
_faces = vp.detect_faces(_img)
check('检出人脸', len(_faces) > 0, f'got={len(_faces)}')
if _faces:
    _f = _faces[0]
    check('★ Face.landmarks 有 5 个点 (以前被扔掉了)',
          _f.landmarks is not None and len(_f.landmarks) == 5,
          f'got={_f.landmarks}')
    check('right_eye / left_eye 有值',
          _f.right_eye is not None and _f.left_eye is not None)
    # ⚠️ YuNet 的「右眼」是**本人的**右眼 = 观众看到的**左边** ——
    #    所以别去固定哪个下标对应哪只眼, 看**两个点都在不在**画的位置附近
    _drawn = [(605, 150), (675, 150)]
    _got = [(_f.landmarks[0][0], _f.landmarks[0][1]),
            (_f.landmarks[1][0], _f.landmarks[1][1])]
    _ok = all(any(abs(gx - dx) < 25 and abs(gy - dy) < 25
                  for dx, dy in _drawn) for gx, gy in _got)
    check('两个眼睛关键点都落在画的位置附近 (允许 25px)',
          _ok, f'got={[(round(g[0]), round(g[1])) for g in _got]}')
    check('这张脸的眼睛读得出睁度 (不是 None)',
          vp.eye_openness(cv2, _img, _f, _f.right_eye) is not None)

# ---------------------------------------------------------------------------
section('7. 界面: 「排除闭眼」开关')
# ---------------------------------------------------------------------------
from PySide6.QtWidgets import QApplication  # noqa: E402

_app = QApplication.instance() or QApplication([])
import video_qt  # noqa: E402
from video_core import VideoInfo  # noqa: E402

_tmp = os.path.join(os.path.expanduser('~'), '.vdcheck-eye-test')
os.makedirs(_tmp, exist_ok=True)
_info = VideoInfo(
    rel_path='a.mp4', title='a.mp4', resolution='1920x1080', frame_rate='25.00',
    bitrate_kbps=40000, video_codec='h264', audio_codec='aac', audio_channels=2,
    audio_sample_rate=48000, duration='00:10:00', file_size=1024,
    container_format='mp4', bitrate_std=30000, sample_rate_std=48,
    is_passing=True, sample_rate_passing=True,
    full_path=os.path.join(_tmp, 'a.mp4'), duration_seconds=600.0,
    frame_rate_fps=25.0)

win = video_qt.MainWindow()
dlg = video_qt.SnapshotDialog(win, [_info], os.path.join(_tmp, 'poster'))
panel = dlg._poster_panel
check('面板上有「排除闭眼」勾选框', hasattr(panel, 'closed_eye_check'))
check('默认勾上', panel.closed_eye_check.isChecked())
check('文案是「排除闭眼」', panel.closed_eye_check.text() == '排除闭眼',
      f"got={panel.closed_eye_check.text()!r}")

panel._state = 'running'
panel.closed_eye_check.setEnabled(False)
check('跑的时候锁住', not panel.closed_eye_check.isEnabled())
panel.handle_message(('best_done', (0, 1, False)))
check('跑完恢复', panel.closed_eye_check.isEnabled())

# worker 真的把勾选状态传下去了
_seen = {}
_orig = vp.analyze_video


def _spy(*a, **kw):
    _seen['exclude_closed_eyes'] = kw.get('exclude_closed_eyes')
    raise RuntimeError('__stop__')


vp.analyze_video = _spy
try:
    panel.start(os.path.join(_tmp, 'poster'))
    import time
    t0 = time.time()
    while time.time() - t0 < 10:
        _app.processEvents()
        if _seen:
            break
        time.sleep(0.05)
finally:
    vp.analyze_video = _orig
check('★ worker 把「排除闭眼」传给了 analyze_video',
      _seen.get('exclude_closed_eyes') is True,
      f"got={_seen.get('exclude_closed_eyes')!r}")

panel.cancel()
dlg.close()
win.close()

# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
