"""人物海报 —— 从视频里挑出「含主要人物、画面干净、有美感」的帧。

与 `video_core.py` 平级, 但**单独一个模块**:
`video_core` 是「跟界面无关的通用计算」, 这里是**一整个功能**的逻辑
(检测 + 评分 + 跟踪 + 选片), 塞进 core 会把它撑成几千行。

**依赖 OpenCV** (`opencv-contrib-python-headless>=4.8,<5`)。OpenCV **不是**
硬依赖 —— `import video_poster` 在没装 OpenCV 的机器上也应该能成功
(只是用到人脸检测的函数会报错), 这样打包/测试的分支能优雅降级。

## 为什么用 YuNet (而不是 SCRFD / Haar)

- **侧脸要能检** → Haar 级联只检正脸, 不行
- **YuNet 只有 227KB** → 直接打进 exe, 不用联网下载
- **OpenCV 4.12 内置 `cv2.FaceDetectorYN`** → 不需要 onnxruntime, 不需要 torch

模型: `face_detection_yunet_2023mar.onnx` (MIT 许可, 来自 opencv_zoo)
⚠️ 必须用 `2023mar` (固定输入形状); `2026may` 是动态输入, 需要 OpenCV 5.x

## 许可

OpenCV = Apache 2.0, YuNet = MIT → **可商用**
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

#: YuNet 模型的文件名 (打进 exe 后放在 models/ 下)
YUNET_MODEL_NAME = 'face_detection_yunet_2023mar.onnx'

#: 人脸检测的输入尺寸 (缩略图) —— 越小越快, 320 已经够准 (实测 356 帧/秒)
YUNET_INPUT_SIZE = 320

#: 人脸置信度阈值 (opencv_zoo demo 用 0.9, 但我们宁可多检 → 0.6)
YUNET_CONF_THRESHOLD = 0.6

#: NMS 阈值 (opencv_zoo demo 默认)
YUNET_NMS_THRESHOLD = 0.3

#: 两条轨迹合并的最大时间间隔 (秒) —— 用户 2026-12-02 拍板
TRACK_MERGE_GAP_SECONDS = 5.0

#: 两条轨迹合并的最大水平距离 (占画面宽度的比例)
TRACK_MERGE_MAX_DX = 0.25

#: 两条轨迹合并时允许的面积比范围 (0.5 ~ 2.0)
TRACK_MERGE_MIN_AREA_RATIO = 0.5
TRACK_MERGE_MAX_AREA_RATIO = 2.0

#: 主体框面积占比的合理范围 —— 太小(人物不明确) / 太大(怼脸或局部) 都扣分
#:
#: ⚠️ **上限 2026-12-05 从 0.75 改成 0.50** (用户要求): 主体占满半个
#: 画面 (怼脸特写) 以前算「正常」, 现在开始扣分 —— 半张脸以上的主体
#: 不适合当海报 (构图上太挤, 也认不出是谁)。
#:
#: 扣分是**渐变**的: 占比 50% 还是满分, 超过以后按 `0.50 / 占比 × 0.5` 往下掉
#: (占满整幅画面 → 主体性这一项只剩 1/4)。
SUBJECT_MIN_AREA_RATIO = 0.03
SUBJECT_MAX_AREA_RATIO = 0.50

#: 主体「太大」时的**平滑过渡**从哪结束 (上限的 1.5 倍 = 75%)
#:
#: 2026-12-05: 上限从 75% 降到 50% 时, 50% 那里留下一个**断崖**
#: (刚过线 → 主体性从 1.000 一下掉到 0.643)。现在用 smoothstep 在
#: `MAX` ~ `MAX × 这个系数` 这一段平滑地过渡, 过了这段就是旧公式。
SUBJECT_OVERSIZE_RAMP = 1.5

#: 主体「太小」时的**平滑过渡**从哪开始 (下限的 1/1.5 = 2%)
#:
#: 下限那边**本来也有**一个同款的断崖 (3.0% → 1.000, 2.9% → 0.483),
#: 2026-12-05 按用户要求一起改平滑 —— 跟上限那边对称。
SUBJECT_UNDERSIZE_RAMP = 1.5

#: 构图理想中心 (横坐标, 纵坐标) —— 黄金分割点附近
COMPOSITION_CENTER = (0.5, 0.45)

#: 竖屏视频的中心点略高 (人脸通常在偏上)
COMPOSITION_CENTER_PORTRAIT = (0.5, 0.42)

#: 不知道分辨率时的兜底 —— 按 1080p 算 (= 2026-12-05 之前的行为)
REFERENCE_FRAME_W = 1920

#: 去重时主体中心的最大位移 (单位: `METRIC_WIDTH` 宽的画布上的像素)
#:
#: ⚠️ 2026-12-05 之前是**原始像素**的 40px —— 同一个数字在不同分辨率下
#: 含义完全不同:
#:
#: | 分辨率 | 40px 相当于画面宽的 |
#: |---|---|
#: | 720p | 3.1% |
#: | 1080p | 2.1% |
#: | 4K | **1.0%** |
#:
#: → 4K 里「人动了 40px」根本不算动 (于是同一镜头被当成不同画面),
#: 720p 里却算动了很多 → 「最多 N 张」在 4K 下容易凑满, 720p 下不容易。
#:
#: 现在统一到 `METRIC_WIDTH` 宽的画布 → **20px = 画面宽的 2.08%**,
#: 也就是 **1080p 的行为跟以前一模一样**, 另外两档向它看齐。
DEDUP_METRIC_PX = 20

#: 质量指标在**多宽**的缩略图上算 (2026-12-05)
#:
#: 原来在**原分辨率**上算 Laplacian / Canny —— 4K 一帧要扫 830 万像素,
#: 实测 **18.6 ms/帧**, 是整个流程的大头 (4K/10 分钟素材里占 57%)。
#: 清晰度/亮度/对比度/边缘密度都是逐像素统计量, 在 960 宽上算结果几乎
#: 不变, 但快 16 倍。
#:
#: 顺带修掉一个隐患: Laplacian 方差**随分辨率变** —— 同一段内容原生渲染,
#: 720p 420 / 1080p 342 / 4K 294 (差 43%), 所以原来的 `/300` 满分线对 4K
#: 偏严 (4K 视频的清晰度分会系统性偏低)。统一到 960 宽后三个分辨率都落在
#: **~290**, 跨分辨率可比了 —— **阈值不用改**。
METRIC_WIDTH = 960

#: 只抽视频**中间**这一段 (2026-12-05) —— 前 15% 是片头、后 15% 是片尾,
#: 基本没有可用画面, 白抽也白费时间 (解码 + JPEG 编码 + 逐帧分析都白做)。
#:
#: 0.70 = 中间 70%。传 `duration_seconds` 才会生效 (不知道时长就抽全片)。
SAMPLE_WINDOW = 0.70

#: 从 ffmpeg 管道里一次读多少字节 (2026-12-04)
#:
#: 帧与帧之间靠 JPEG 的 EOI 标记 (`\xff\xd9`) 切分 —— JPEG 的熵编码段里
#: 遇到 0xFF 会做字节填充, 所以 FFD9 **只可能**出现在一帧的结尾, 切分是安全的。
#:
#: 64 KB 是「峰值内存」和「系统调用次数」的折中: 峰值 ≈ 读取块 + 一帧,
#: **不随视频变长而涨** (整段读的话, 峰值 = 整个采样流)。
_STREAM_CHUNK = 64 * 1024

#: 单帧 JPEG 的体积上限 —— 超过这个数还找不到 FFD9, 说明流坏了 (不是帧大)
_MAX_FRAME_BYTES = 32 * 1024 * 1024

# ---------------------------------------------------------------------------
# 硬字幕检测 (2026-12-05) —— 「这一帧像不像有一排字幕」
# ---------------------------------------------------------------------------
#: 字幕可能出现的两条带 (占画面**高度**的比例): 底部 + 顶部。
#:
#: 中间那条 (0.26~0.60) 不看 —— 字幕极少出现在画面正中, 而那里恰恰是
#: 人物所在的地方 (误判代价最大)。
SUBTITLE_BANDS = ((0.60, 0.99), (0.0, 0.26))

#: 自适应阈值的参数 (在 960 宽的画布上算): 窗口 21px / 偏移 7
#:
#: 用**自适应**阈值而不是全局 Otsu —— 字幕是「局部很亮」的东西, 全局
#: 阈值在亮场景 (雪地/天空) 上会把整幅图都算成「字」。
SUBTITLE_ADAPTIVE_BLOCK = 21
SUBTITLE_ADAPTIVE_C = 7

#: 「像字」的连通块的高度范围 (像素, 在 960 宽的画布上)
#:
#: 下限 9px: 太小的是噪点/纹理, 不是字。上限按画面高度的比例 —— 字号
#: 缩到 960 宽之后是**跟原分辨率无关**的 (1080p 的 40px 字幕 → 960 宽
#: 画布上就是 20px; 4K 的 80px → 同样是 20px)。
SUBTITLE_MIN_H = 9
SUBTITLE_MAX_H_FRAC = 0.10

#: 「像字」的连通块至少要**多实** (面积 / 外接框面积)
#:
#: 实心填充的汉字是 0.3~0.7; 0.08 这个下限是为了**空心/描边**的字幕
#: (有些字幕只有轮廓) 也能认出来, 同时把散落的噪点挡在外面。
SUBTITLE_MIN_FILL = 0.08

#: 字幕分超过这个值 → 当成「这一帧有字幕」(硬排除的门槛)
#:
#: 定的依据 (实测, 12 张真实干净帧 + 60 张合成字幕帧):
#: 门槛 0.50 → 干净帧误判 1/12, 字幕帧认出 68%。
SUBTITLE_EXCLUDE_LIMIT = 0.50

#: 打分时按字幕分**扣**多少 (加性, 最多扣这么多)
#:
#: ⚠️ 用**加性**不用乘法 —— 乘法会被末尾的 clamp 吃掉 (跟「时长加成」
#: 那个问题一样: 好的帧都顶到 1.0, 乘什么都还是 1.0)。
SUBTITLE_PENALTY = 0.30

# ---------------------------------------------------------------------------
# 闭眼检测 (2026-12-05) —— 「画面里的人是不是全都闭着眼」
# ---------------------------------------------------------------------------
#: 睁度阈值: **睁度** (关键点附近暗块的高度 / 脸高) 低于它就算闭着眼
#:
#: 实测 (真实素材, 扫出 7 个有人脸的采样点):
#:
#: | | 睁度 |
#: |---|---|
#: | 真实睁眼 (脸高 410~438px) | 0.054 ~ 0.094 |
#: | 真实睁眼 (同一张脸缩到 85~96px) | 0.055 ~ 0.075 |
#: | 闭眼 (上面两档都试了) | 0.007 ~ 0.033 |
#:
#: → 0.04 落在中间, 两边都有余量。**与分辨率无关** (分母是脸高)。
#:
#: ⚠️ 这是在**一段户外视频**上标的 —— 你的剧集/动画可能不一样。
#:    不准就调这个常量。
EYE_CLOSED_THRESHOLD = 0.04

#: 眼睛区域的裁剪 (相对脸框 / 相对眼睛关键点)
EYE_CROP_W_FRAC = 0.30       # 宽 = 脸宽的 30%
EYE_CROP_H_FRAC = 0.16       # 高 = 脸高的 16%
EYE_CROP_DOWN_FRAC = 0.02    # 相对关键点往下偏 2% 脸高 (把眉毛挡在外面)

#: 「暗块」的判定: 比 (中位数 − K × MAD) 暗的像素
EYE_DARK_K = 1.5


# ---------------------------------------------------------------------------
# OpenCV 的加载 —— 必须是**惰性**的, 而且失败不能炸 import
# ---------------------------------------------------------------------------

def _cv2():
    """拿到 cv2 模块; 没装就抛一个说人话的异常。"""
    try:
        import cv2  # noqa: PLC0415  (故意放在函数里 —— 惰性导入)
    except ImportError as exc:  # pragma: no cover - 环境问题, 不是逻辑问题
        raise RuntimeError(
            '需要 OpenCV: pip install "opencv-contrib-python-headless>=4.8,<5"'
        ) from exc
    return cv2


def opencv_available() -> bool:
    """OpenCV 装了没? (装了**且**能用才算数)"""
    try:
        cv2 = _cv2()
    except RuntimeError:
        return False
    return hasattr(cv2, 'FaceDetectorYN') or hasattr(cv2, 'CascadeClassifier')


def yunet_model_path() -> str:
    """YuNet 模型的路径。

    打包后模型在 `sys._MEIPASS/models/` 下 —— 和现有的 `ffprobe/` 机制
    **完全同一个模式** (见 `video_core.get_ffprobe_path`)。
    """
    base = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
    local = os.path.join(base, 'models', YUNET_MODEL_NAME)
    if os.path.exists(local):
        return local
    # 开发时: 项目根下的 models/
    root = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(root, 'models', YUNET_MODEL_NAME)


def yunet_model_available() -> bool:
    """模型文件在不在?"""
    return os.path.exists(yunet_model_path())


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------

class AnalysisCancelled(Exception):
    """分析被中途取消 (用户点了「停止」)。

    ⚠️ **这不是错误** —— 调用方要区别对待: 不算失败、不计入进度计数。
    (2026-12-05: 以前「停止」在分析期间根本不生效, 得等整个视频分析完)
    """


@dataclass
class Face:
    """检测到的一张脸。

    x, y, w, h 是**原图**坐标 (不是缩略图坐标)。
    """
    x: int
    y: int
    w: int
    h: int
    score: float = 0.0
    #: YuNet 给的 5 个关键点 (**原图**坐标): 右眼 / 左眼 / 鼻尖 /
    #: 右嘴角 / 左嘴角。`None` = 检测器没给关键点 (Haar 兜底路径)。
    #:
    #: ⚠️ 2026-12-05 以前这些关键点被**扔掉了** —— 留着它们才能判
    #: 「闭着眼」(见 `eye_openness`)。实测准度: 脸高 190px 时眼睛关键点
    #: 的误差约 10px。
    landmarks: tuple[tuple[float, float], ...] | None = None

    @property
    def area(self) -> int:
        return self.w * self.h

    @property
    def cx(self) -> float:
        """中心 x (原图坐标)"""
        return self.x + self.w / 2.0

    @property
    def cy(self) -> float:
        """中心 y (原图坐标)"""
        return self.y + self.h / 2.0

    @property
    def right_eye(self) -> tuple[float, float] | None:
        """右眼中心 (原图坐标) —— 没有关键点就 None。"""
        if not self.landmarks or len(self.landmarks) < 2:
            return None
        return self.landmarks[0]

    @property
    def left_eye(self) -> tuple[float, float] | None:
        """左眼中心 (原图坐标) —— 没有关键点就 None。"""
        if not self.landmarks or len(self.landmarks) < 2:
            return None
        return self.landmarks[1]


@dataclass
class FrameScore:
    """一帧的评分结果 (纯数据, 便于测试)。"""
    index: int = 0            # 采样序号 (0 起)
    timestamp: float = 0.0    # 在视频里的秒数
    faces: list[Face] = field(default_factory=list)
    sharpness: float = 0.0    # Laplacian 方差 (越大越清晰)
    brightness: float = 0.0   # 灰度均值
    contrast: float = 0.0     # 灰度标准差
    clutter: float = 0.0      # 背景边缘密度 (越大越杂乱)
    scene_corr: float = 1.0   # 与上一帧的直方图相关性 (越小越像转场)
    subject: Face | None = None
    score: float = 0.0
    #: 这一帧所在画面的**宽度** (像素) —— 去重时要按它换算到统一的
    #: 坐标系 (见 `frames_similar`)。填 0 或不填 → 按 `REFERENCE_FRAME_W`
    #: (1080p) 处理, 也就是 2026-12-05 之前的行为。
    frame_w: int = REFERENCE_FRAME_W
    #: 这一帧「像有一排字幕」的程度 (0~1) —— 2026-12-05。
    #: 由 `subtitle_score()` 算, 打分时按它扣分 (海报上带字幕很难看)。
    subtitle: float = 0.0
    #: 这一帧里的人**是不是全都闭着眼** —— 2026-12-05。
    #: 闭着眼的画面当海报很难看 (看着像睡着了)。判不出来时是 False (不拒)。
    eyes_closed: bool = False

    @property
    def n_faces(self) -> int:
        return len(self.faces)


@dataclass
class Track:
    """一条人物轨迹 (同一个人的一段连续出现)。"""
    track_id: int = 0
    frames: list[int] = field(default_factory=list)   # 采样序号
    timestamps: list[float] = field(default_factory=list)
    boxes: list[tuple[int, int, int, int]] = field(default_factory=list)
    total_seconds: float = 0.0


# ---------------------------------------------------------------------------
# 纯函数: 场景检测 / 质量指标 / 评分 / 轨迹合并 / 去重 / 选片
# ---------------------------------------------------------------------------

def is_scene_cut(corr: float, threshold: float = 0.7) -> bool:
    """这一帧是不是转场/画面突变?

    `corr` 是与上一帧的直方图相关性 (0~1)。
    """
    return corr < threshold


def composition_score(cx_ratio: float, cy_ratio: float,
                      portrait: bool = False) -> float:
    """构图分 (0~1): 主体中心离画面中心越近越高。

    cx_ratio / cy_ratio 是主体中心**归一化**到 0~1 的坐标。
    """
    tx, ty = COMPOSITION_CENTER_PORTRAIT if portrait else COMPOSITION_CENTER
    dx = abs(cx_ratio - tx) * 1.5
    dy = abs(cy_ratio - ty)
    return max(0.0, 1.0 - (dx + dy))


def sharpness_score(laplacian_variance: float) -> float:
    """清晰度分 (0~1): Laplacian 方差归一化 (300 视为满分)。"""
    return max(0.0, min(1.0, laplacian_variance / 300.0))


def brightness_score(mean_intensity: float) -> float:
    """亮度分 (0~1): 均值 130 最佳, 偏离越多扣得越多。"""
    return max(0.0, 1.0 - abs(mean_intensity - 130.0) / 130.0)


def contrast_score(std_intensity: float) -> float:
    """对比度分 (0~1): 标准差 60 视为满分。"""
    return max(0.0, min(1.0, std_intensity / 60.0))


def clutter_score(background_edge_density: float) -> float:
    """干净度分 (0~1): 背景边缘密度越低越干净 (这里直接返回「不杂乱」)。"""
    return max(0.0, 1.0 - min(1.0, background_edge_density / 30.0))


def _smoothstep(t: float) -> float:
    """经典 smoothstep: 0~1 → 0~1, **两端斜率都是 0**。

    用它做过渡 → 曲线在两端是「平着接上去」的, 不会有折角。
    """
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def _oversize_area_part(ratio: float) -> float:
    """主体**太大**时的面积项 (0.25 ~ 1.0)。

    ⚠️ 2026-12-05 改: 原来直接用 `MAX / ratio × 0.5` —— 在 `ratio == MAX`
    那里有个**断崖** (刚过线 → 1.000 一下掉到 0.643, 中间差 36 分)。
    现在改成**平滑过渡**:

    · `MAX` ~ `MAX × 1.5` 这一段: 用 smoothstep 从 **1.0** 平滑地降到
      旧曲线的值
    · `MAX × 1.5` 之后: **就是旧公式**, 一个字没改

    → 断崖没了 (两端斜率都是 0, C¹ 连续), 而「占满画面」这种极端情况
    扣得**一样狠** (0.25 → 主体性 0.475, 与以前完全一致)。
    """
    tail = max(0.0, SUBJECT_MAX_AREA_RATIO / ratio) * 0.5
    ramp_end = SUBJECT_MAX_AREA_RATIO * SUBJECT_OVERSIZE_RAMP
    if ratio >= ramp_end:
        return tail
    t = (ratio - SUBJECT_MAX_AREA_RATIO) / (ramp_end - SUBJECT_MAX_AREA_RATIO)
    return 1.0 - (1.0 - tail) * _smoothstep(t)


def _undersize_area_part(ratio: float) -> float:
    """主体**太小**时的面积项 (0 ~ 1)。

    ⚠️ 2026-12-05 改: 原来是 `ratio / MIN × 0.5` —— 在 `ratio == MIN`
    那里也有个**断崖** (刚过线 → 1.000 一下掉到 0.483)。现在跟上限那边
    **对称**地改成平滑过渡:

    · `MIN / 1.5` ~ `MIN` 这一段: 用 smoothstep 从旧曲线的值平滑地升到
      **1.0**
    · `MIN / 1.5` 之下: **就是旧公式**, 一个字没改
    """
    tail = max(0.0, ratio / SUBJECT_MIN_AREA_RATIO) * 0.5
    ramp_start = SUBJECT_MIN_AREA_RATIO / SUBJECT_UNDERSIZE_RAMP
    if ratio <= ramp_start:
        return tail
    t = (ratio - ramp_start) / (SUBJECT_MIN_AREA_RATIO - ramp_start)
    return tail + (1.0 - tail) * _smoothstep(t)


def subject_score(face: Face | None, frame_w: int, frame_h: int,
                  n_faces: int) -> float:
    """主体性分 (0~1)。

    - 没人脸 → 0
    - 面积占比在合理区间 → 满分, 超出就打折 (两头都是**平滑**过渡)
    - 1~2 张脸最佳 (用户要「一个或者两个」)
    """
    if face is None or frame_w <= 0 or frame_h <= 0:
        return 0.0
    ratio = face.area / float(frame_w * frame_h)
    if ratio < SUBJECT_MIN_AREA_RATIO:
        area_part = _undersize_area_part(ratio)
    elif ratio > SUBJECT_MAX_AREA_RATIO:
        area_part = _oversize_area_part(ratio)
    else:
        area_part = 1.0
    if n_faces <= 0:
        count_part = 0.0
    elif n_faces <= 2:
        count_part = 1.0
    else:
        count_part = max(0.0, 1.0 - (n_faces - 2) * 0.25)
    return area_part * 0.7 + count_part * 0.3


def frame_score(fs: FrameScore, frame_w: int, frame_h: int,
                portrait: bool = False, duration_weight: float = 1.0) -> float:
    """给一帧打总分 (0~1)。

    权重: 主体性 0.30 / 清晰度 0.20 / 构图 0.15 / 亮度 0.15 /
    对比度 0.10 / 干净度 0.10

    `duration_weight` 是「这个主体出现得有多久」的加成 (1.0 = 不加权)。
    """
    if fs.subject is None:
        return 0.0
    cx_ratio = fs.subject.cx / frame_w if frame_w else 0.5
    cy_ratio = fs.subject.cy / frame_h if frame_h else 0.5
    sub = subject_score(fs.subject, frame_w, frame_h, fs.n_faces)
    comp = composition_score(cx_ratio, cy_ratio, portrait)
    sharp = sharpness_score(fs.sharpness)
    bright = brightness_score(fs.brightness)
    contr = contrast_score(fs.contrast)
    clean = clutter_score(fs.clutter)

    total = (0.30 * sub + 0.20 * sharp + 0.15 * comp +
             0.15 * bright + 0.10 * contr + 0.10 * clean)
    # ⚠️ **有字幕 → 扣分** (2026-12-05): 海报上带字幕很难看。
    # 用**加性**扣分, 不用乘法 —— 乘法的效果会被末尾的 clamp 吃掉
    # (跟「时长加成」一个毛病: 好的帧都顶到 1.0, 乘什么都还是 1.0)。
    total -= SUBTITLE_PENALTY * (fs.subtitle or 0.0)
    # 出现时间越久 → 越可能是「主要人物」→ 加成 (最多 +50%)
    total *= duration_weight
    return max(0.0, min(1.0, total))


def should_merge_tracks(a: Track, b: Track, frame_w: int,
                        gap_seconds: float = TRACK_MERGE_GAP_SECONDS) -> bool:
    """两条轨迹是不是同一个人?

    三个条件**全部**满足才合并:
    1. 时间间隔 < `gap_seconds` (用户 2026-12-02 拍板: 5 秒)
    2. 水平距离 < 画面宽度的 25%
    3. 面积比在 0.5~2.0 之间 (大小差不多)

    条件 1 是关键 —— 没有它, 同一个人消失 10 秒再出现会被算成两个人,
    「出现时间最长」的统计就废了。
    """
    if not a.timestamps or not b.timestamps:
        return False
    gap = abs(b.timestamps[0] - a.timestamps[-1])
    if gap > gap_seconds:
        return False
    if not a.boxes or not b.boxes:
        return False
    ax, ay, aw, ah = a.boxes[-1]
    bx, by, bw, bh = b.boxes[0]
    if frame_w <= 0:
        return False
    dx = abs((ax + aw / 2.0) - (bx + bw / 2.0)) / frame_w
    if dx > TRACK_MERGE_MAX_DX:
        return False
    area_a = max(1, aw * ah)
    area_b = max(1, bw * bh)
    ratio = area_a / float(area_b)
    return TRACK_MERGE_MIN_AREA_RATIO <= ratio <= TRACK_MERGE_MAX_AREA_RATIO


def merge_tracks(tracks: list[Track], frame_w: int,
                 gap_seconds: float = TRACK_MERGE_GAP_SECONDS) -> list[Track]:
    """把「同一个人」的轨迹合并。

    按时间顺序处理: 每条新轨迹尝试并进已有轨迹 (可以链式合并)。
    返回按**总时长**从长到短排好的轨迹。

    ⚠️ **现在跑的是全部有脸的帧** (2026-12-05), 不只是 top 50 的候选 ——
    所以合并的规模大了一个量级, 这里加了剪枝:

    合并要求两条轨迹的时间间隔 ≤ `gap_seconds`, 而轨迹是**按时间顺序**
    处理的 → 早就结束的老轨迹**不可能**再合并上, 直接跳过。
    `recent` 保持与 `merged` 一致的**插入顺序**, 所以「第一个能合并上的」
    和以前完全一样 —— 语义不变, 只是从 O(n²) 变成 O(n × 最近的几条)。
    """
    if not tracks:
        return []
    ordered = sorted(tracks, key=lambda t: (t.timestamps[0] if t.timestamps else 0.0))
    merged: list[Track] = []
    recent: list[Track] = []          # 最近还有可能合并上的那些 (merged 的子集)
    for tr in ordered:
        if not tr.timestamps:
            # 空轨迹: 保留 (和以前一样), 但不参与合并
            merged.append(Track(track_id=len(merged), frames=list(tr.frames),
                                timestamps=list(tr.timestamps),
                                boxes=list(tr.boxes), total_seconds=0.0))
            continue
        first_ts = tr.timestamps[0]
        # 剪掉「老到不可能合并上」的 (它们的 should_merge_tracks 一定是 False)
        recent = [m for m in recent
                  if m.timestamps and (first_ts - m.timestamps[-1]) <= gap_seconds]
        placed = False
        for m in recent:
            if should_merge_tracks(m, tr, frame_w, gap_seconds):
                m.frames.extend(tr.frames)
                m.timestamps.extend(tr.timestamps)
                m.boxes.extend(tr.boxes)
                m.total_seconds = _track_seconds(m)
                placed = True
                break
        if not placed:
            merged.append(Track(track_id=len(merged), frames=list(tr.frames),
                                timestamps=list(tr.timestamps),
                                boxes=list(tr.boxes),
                                total_seconds=_track_seconds(tr)))
            recent.append(merged[-1])
    merged.sort(key=lambda t: t.total_seconds, reverse=True)
    for i, t in enumerate(merged):
        t.track_id = i
    return merged


def _track_seconds(track: Track) -> float:
    """一条轨迹的「出现时长」。

    按**采样帧数 × 采样间隔**算, 而不是首尾时间差 —— 首尾差会把
    「中间断了一下」的情况算短了。
    """
    if not track.frames or len(track.frames) < 2:
        return 0.0
    gaps = [b - a for a, b in zip(track.frames, track.frames[1:])]
    typical = sum(gaps) / len(gaps) if gaps else 1.0
    return typical * (len(track.frames) - 1)


def duration_weights(frames: list[FrameScore],
                     tracks: list[Track]) -> dict[int, float]:
    """每一帧 → 「它那个人出现得有多久」的加成 (1.0 ~ 1.5)。 (2026-12-05)

    帧属于哪条轨迹: **精确**映射 (轨迹就是用这些帧建的) —— 找不到就退
    化成「时间最近的那条」。两种算法结果一致 (一条轨迹里的那个时间戳
    离它自己最近, 距离 0)。

    加成 = 1.0 + 0.5 × (这条轨迹的时长 / 最长轨迹的时长)。
    """
    if not tracks:
        return {}
    track_seconds = {t.track_id: t.total_seconds for t in tracks}
    max_seconds = max(track_seconds.values()) if track_seconds else 0.0
    owner: dict[int, int] = {}
    for t in tracks:
        for idx in t.frames:
            owner[idx] = t.track_id

    out: dict[int, float] = {}
    for fs in frames:
        tid = owner.get(fs.index)
        if tid is None:
            tid = _nearest_track_id(fs, tracks)
        if tid is not None and max_seconds > 0:
            out[fs.index] = 1.0 + 0.5 * (
                track_seconds.get(tid, 0.0) / max_seconds)
        else:
            out[fs.index] = 1.0
    return out


def _nearest_track_id(fs: FrameScore, tracks: list[Track]) -> int | None:
    """离这一帧**时间最近**的那条轨迹 (粗配的兜底)。"""
    best_id = None
    best_d = None
    for t in tracks:
        for ts in t.timestamps:
            d = abs(ts - fs.timestamp)
            if best_d is None or d < best_d:
                best_d = d
                best_id = t.track_id
    return best_id


def metric_center(face: Face, frame_w: int) -> tuple[float, float]:
    """主体中心在 `METRIC_WIDTH` 宽的画布上的坐标。

    ⚠️ **一律换算** (宽的视频缩小、窄的视频放大坐标) —— 只在不缩不放的
    情况下才等于「画面宽的 2.08%」这个比例。窄于 960 的视频 (854x480
    之类) 原样保留的话, 阈值会变成画面宽的 2.34%, 又不一致了。

    这里只是**换算坐标**, 不缩图 —— 所以「放大」不花任何时间。
    宽度未知 → 按 `REFERENCE_FRAME_W` (1080p) 算。
    """
    if frame_w <= 0:
        frame_w = REFERENCE_FRAME_W
    sx = METRIC_WIDTH / float(frame_w)
    return face.cx * sx, face.cy * sx


def frames_similar(a: FrameScore, b: FrameScore) -> bool:
    """两帧是不是「几乎一样」 (用来去重)。

    用主体框的位置 + 面积 + 时间戳来判 —— 比像素哈希便宜得多,
    而且对「同一个镜头里相邻采样帧」足够准。

    ⚠️ **位移阈值是在统一坐标系里算的** (2026-12-05): 两个主体的中心
    先换算到 `METRIC_WIDTH` 宽的画布, 再比 `DEDUP_METRIC_PX`。
    以前是直接比**原始像素**的 40px → 同一个阈值在 720p / 1080p / 4K 下
    含义完全不同 (见 `DEDUP_METRIC_PX` 的注释) → 「最多 N 张」在 4K 下
    容易凑满、720p 下不容易。
    """
    if a.subject is None or b.subject is None:
        return False
    if abs(a.timestamp - b.timestamp) < 0.5:
        return True
    ax, ay = metric_center(a.subject, a.frame_w)
    bx, by = metric_center(b.subject, b.frame_w)
    if abs(ax - bx) > DEDUP_METRIC_PX or abs(ay - by) > DEDUP_METRIC_PX:
        return False
    ra = max(1, a.subject.area)
    rb = max(1, b.subject.area)
    ratio = max(ra, rb) / float(min(ra, rb))
    return ratio <= 1.35


def select_best(scored: list[FrameScore], limit: int = 3,
                track_of: dict[int, int] | None = None,
                track_seconds: dict[int, float] | None = None,
                max_seconds: float = 0.0) -> list[FrameScore]:
    """从候选里挑出最好的 N 帧。

    ⚠️ `track_of` / `track_seconds` / `max_seconds` 这三个参数**没有用到**
    (时长加权早在 `analyze_video` 里就做完了, 分数已经是加权后的) ——
    留着是为了不打破调用方, 别照着它们的说明理解这个函数。
    """
    if limit <= 0 or not scored:
        return []
    usable = [s for s in scored if s.subject is not None and s.score > 0]
    if not usable:
        return []
    ordered = sorted(usable, key=lambda s: s.score, reverse=True)
    chosen: list[FrameScore] = []
    for cand in ordered:
        if len(chosen) >= limit:
            break
        if any(frames_similar(cand, c) for c in chosen):
            continue
        chosen.append(cand)
    chosen.sort(key=lambda s: s.timestamp)
    return chosen


# ---------------------------------------------------------------------------
# 需要 OpenCV 的部分: 抽帧 / 检测 / 质量指标
# ---------------------------------------------------------------------------

def _detect_faces_yunet(cv2, bgr) -> list[Face]:
    """用 YuNet 检测人脸 (支持侧脸)。

    送**缩略图**进去 —— 320×320 实测 356 帧/秒, 而人脸在 1080p 里
    通常远大于 10×10, 缩略后仍在 YuNet 的检测范围内。
    """
    import numpy as np  # noqa: PLC0415

    h, w = bgr.shape[:2]
    scale = YUNET_INPUT_SIZE / max(w, h)
    small_w = max(1, int(round(w * scale)))
    small_h = max(1, int(round(h * scale)))
    small = cv2.resize(bgr, (small_w, small_h))

    net = _yunet_net(cv2)
    net.setInputSize((small_w, small_h))
    _, faces = net.detect(small)
    if faces is None:
        return []
    out: list[Face] = []
    for f in faces:
        x, y, fw, fh = (float(v) for v in f[:4])
        score = float(f[-1])
        # ⚠️ **关键点要留着** (2026-12-05): YuNet 每一行是
        #    [x, y, w, h, 右眼x, 右眼y, 左眼x, 左眼y, 鼻x, 鼻y,
        #     右嘴角x, 右嘴角y, 左嘴角x, 左嘴角y, 置信度]
        #    —— 眼睛那两个是判「闭着眼」的关键 (见 `eye_openness`)。
        #    坐标要**换算回原图** (检测是在缩略图上做的)。
        lms = None
        if len(f) >= 15:
            lms = tuple((float(a) / scale, float(b) / scale)
                        for a, b in np.array(f[4:14]).reshape(5, 2))
        out.append(Face(
            x=int(x / scale), y=int(y / scale),
            w=int(fw / scale), h=int(fh / scale),
            score=score,
            landmarks=lms,
        ))
    del np
    return out


_YUNET_NET = None


def _yunet_net(cv2):
    """拿到 (并缓存) YuNet 实例。

    `FaceDetectorYN` **不是线程安全的** —— 但每个 worker 线程各自建一个
    (这里用 thread-local 存), 避免跨线程共用。
    """
    holder = getattr(_yunet_local, 'net', None)
    if holder is not None:
        return holder
    path = yunet_model_path()
    if not os.path.exists(path):
        raise RuntimeError(f'找不到 YuNet 模型: {path}')
    net = cv2.FaceDetectorYN.create(
        path, '', (YUNET_INPUT_SIZE, YUNET_INPUT_SIZE),
        YUNET_CONF_THRESHOLD, YUNET_NMS_THRESHOLD, 5000)
    _yunet_local.net = net
    return net


_yunet_local = threading.local()


def _detect_faces_haar(cv2, bgr) -> list[Face]:
    """Haar 级联兜底 (YuNet 不可用时)。

    ⚠️ OpenCV 5.x **删掉了** CascadeClassifier —— 所以这段只在 4.x 下可用。
    """
    d = cv2.data.haarcascades
    out: list[Face] = []
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    gray = cv2.equalizeHist(gray)
    for name in ('haarcascade_frontalface_default.xml',
                 'haarcascade_profileface.xml'):
        path = os.path.join(d, name)
        if not os.path.exists(path):
            continue
        cascade = cv2.CascadeClassifier(path)
        if cascade.empty():
            continue
        for (x, y, w, h) in cascade.detectMultiScale(
                gray, 1.1, 5, minSize=(30, 30)):
            out.append(Face(x=int(x), y=int(y), w=int(w), h=int(h), score=0.5))
    return out


def detect_faces(bgr) -> list[Face]:
    """检测人脸 —— YuNet 优先, 不可用时退回 Haar。"""
    cv2 = _cv2()
    try:
        faces = _detect_faces_yunet(cv2, bgr)
        if faces:
            return faces
        return []
    except Exception:
        if hasattr(cv2, 'CascadeClassifier'):
            return _detect_faces_haar(cv2, bgr)
        return []


def subtitle_score(cv2, bgr) -> float:
    """这一帧「像有一排字幕」的程度 (0~1) —— 2026-12-05。

    说的是**硬字幕** (烧录进画面的字)。软字幕 (外挂字幕文件 / 内嵌字幕轨)
    根本不在画面里 → 海报上不会有 → 不用管。

    **怎么判** (零新依赖, 只用 OpenCV):

    1. 只看**两条带**: 底部 40% + 顶部 26% (字幕极少在画面正中)
    2. **自适应阈值** → 比「局部均值」亮的地方浮出来 (白字/浅色字浮出,
       局部背景被压掉) —— 比全局 Otsu 稳 (亮场景不会被整幅算成字)
    3. 连通块 → 只留「像字」的: 高度 9px~画面高的 10%、实心、不是长条
    4. 按垂直中心**分行** → 每行算一个「像不像一行字」的连续分:
       字数 × 覆盖率 × 字高一致性 × 间距紧密度 × 横向跨度

    **为什么是连续分而不是「有/没有」**: 实测 (12 张真实干净帧 + 60 张
    合成字幕帧) 二值判定的误判/漏判都太高 (门槛 0.5: 干净帧误判 1/12,
    字幕帧漏判 19/60)。但**排序能力很好** (AUC 0.944) —— 「字幕帧排在
    干净帧前面」的概率有 94%。所以它用来**扣分** (排序), 而不是当开关。

    成本: 实测 1.85 ms/帧 (960 宽) —— 而且只对**有脸的帧**算。
    """
    import numpy as np  # noqa: PLC0415 (惰性: 没装 OpenCV 也能 import 本模块)

    h, w = bgr.shape[:2]
    if h < 40 or w < 40:
        return 0.0
    best = 0.0
    max_h = SUBTITLE_MAX_H_FRAC * h
    for b0, b1 in SUBTITLE_BANDS:
        y0 = int(h * b0)
        y1 = max(y0 + 1, int(h * b1))
        band = bgr[y0:y1]
        gray = cv2.cvtColor(band, cv2.COLOR_BGR2GRAY)
        binary = cv2.adaptiveThreshold(
            gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY,
            SUBTITLE_ADAPTIVE_BLOCK, SUBTITLE_ADAPTIVE_C)
        # 闭运算: 把字内部的断点/空洞连上 (别把整行连成一片)
        binary = cv2.morphologyEx(
            binary, cv2.MORPH_CLOSE,
            cv2.getStructuringElement(cv2.MORPH_RECT, (2, 2)))
        n, _labels, stats, _cent = cv2.connectedComponentsWithStats(binary, 8)
        comps = []
        for i in range(1, n):
            x, y, cw, ch, area = stats[i]
            if ch < SUBTITLE_MIN_H or ch > max_h:
                continue          # 太高/太矮 → 不像字
            if area < 10 or area < SUBTITLE_MIN_FILL * cw * ch:
                continue          # 太稀疏 → 是纹理不是字
            if cw > 6 * ch:
                continue          # 一根长条 (栏杆/边框)
            comps.append((x, y, cw, ch))
        if len(comps) < 2:
            continue
        # 按垂直中心分行 (同一行字的中心差不多齐)
        comps.sort(key=lambda c: c[1] + c[3] / 2.0)
        lines: list[list[tuple[int, int, int, int]]] = [[comps[0]]]
        for c in comps[1:]:
            last = lines[-1][-1]
            if abs((c[1] + c[3] / 2.0) - (last[1] + last[3] / 2.0)) \
                    <= max(5, last[3] * 0.6):
                lines[-1].append(c)
            else:
                lines.append([c])
        for line in lines:
            if len(line) < 2:
                continue
            line = sorted(line, key=lambda c: c[0])
            x0 = min(c[0] for c in line)
            x1 = max(c[0] + c[2] for c in line)
            span = (x1 - x0) / float(w)
            hs = [c[3] for c in line]
            ws = [c[2] for c in line]
            hstd = float(np.std(hs)) / max(1.0, float(np.mean(hs)))
            gaps = [line[i + 1][0] - (line[i][0] + line[i][2])
                    for i in range(len(line) - 1)]
            med_w = float(np.median(ws))
            med_gap = float(np.median(gaps)) if gaps else 0.0
            cover = sum(ws) / float(max(1, x1 - x0))
            # 连续分: 字数 × 覆盖率 × 字高一致性 × 间距紧密度 × 横向跨度
            s = (min(1.0, len(line) / 5.0)
                 * min(1.0, cover / 0.55)
                 * max(0.0, 1.0 - hstd / 0.6)
                 * max(0.0, 1.0 - med_gap / (2.5 * med_w))
                 * min(1.0, span / 0.10))
            if s > best:
                best = s
    return float(max(0.0, min(1.0, best)))


def exclude_subtitle_frames(frames: list[FrameScore],
                            limit: float = SUBTITLE_EXCLUDE_LIMIT
                            ) -> list[FrameScore]:
    """踢掉「字幕分」超线的帧 (2026-12-05)。

    ⚠️ **全被踢光就退回全部** —— 绝不能因为「每帧都有字幕」就一颗都不剩
    (那样会弹出「没有找到合适的人物画面」, 比出带字幕的海报更糟)。
    """
    kept = [f for f in frames if f.subtitle <= limit]
    return kept if kept else list(frames)


def eye_openness(cv2, bgr, face: Face,
                 eye_pt: tuple[float, float]) -> float | None:
    """这只眼睛「睁开的程度」= **关键点附近暗块的高度 / 脸高**。

    原理: 睁着的眼睛有一块**竖着的**暗色 (虹膜), 闭着的只有一条**横的**
    细线 (睫毛)。取「离眼睛关键点最近的那个暗块」的高度, 就能量出睁多大。

    ⚠️ **必须用原图** —— 检测是在 320 长边的缩略图上做的, 缩略图里的眼睛
    只有几个像素, 什么都看不出来。

    返回 **None = 判不出来** (脸太小 / 侧脸 / 被头发挡) → 这种情况
    **不拒** (宁可放过, 也不能把好画面误杀)。

    实测 (真实素材): 睁眼 0.049~0.094, 闭眼 0.007~0.033 —— 与分辨率无关
    (分母是脸高)。
    """
    import numpy as np  # noqa: PLC0415 (惰性: 没装 OpenCV 也能 import 本模块)

    fh = face.h
    if fh <= 0:
        return None
    ex, ey = int(eye_pt[0]), int(eye_pt[1])
    cw = max(6, int(face.w * EYE_CROP_W_FRAC))
    ch = max(4, int(fh * EYE_CROP_H_FRAC))
    cx = ex - cw // 2
    cy = ey + int(fh * EYE_CROP_DOWN_FRAC) - ch // 2
    H, W = bgr.shape[:2]
    if cx < 0 or cy < 0 or cx + cw > W or cy + ch > H:
        return None
    crop = cv2.cvtColor(bgr[cy:cy + ch, cx:cx + cw], cv2.COLOR_BGR2GRAY)
    med = float(np.median(crop))
    # ⚠️ MAD 要有**下限** —— 否则一块均匀的区域 (MAD≈0) 会让阈值贴到
    #    中位数上, 半张图都变成「暗块」。
    mad = max(4.0, float(np.median(np.abs(crop - med))))
    dark = (crop < med - EYE_DARK_K * mad).astype(np.uint8) * 255
    n, _labels, stats, cent = cv2.connectedComponentsWithStats(dark, 8)
    ly = ey - cy
    best_h = 0
    for i in range(1, n):
        _x, _y, _w, h_, area = stats[i]
        if area < 4:
            continue
        ccx, ccy = cent[i][0], cent[i][1]
        if abs(ccx - cw / 2.0) > cw * 0.35:
            continue        # 横向离眼睛太远
        if abs(ccy - ly) > ch * 0.6:
            continue        # 竖直离关键点太远 —— **眉毛在这一档**
        if h_ > best_h:
            best_h = int(h_)
    if best_h < 2:
        return None        # 太碎 → 判不出来
    return best_h / float(fh)


def face_eyes_closed(cv2, bgr, face: Face) -> bool:
    """这张脸是不是**闭着眼**。

    **两只都闭**才算 —— 闭一只的不算 (另一只还睁着, 人还是活的)。
    判不出来 (没关键点 / 脸太小 / 侧脸) → False (不拒)。
    """
    r = face.right_eye
    l = face.left_eye
    if r is None or l is None:
        return False
    ro = eye_openness(cv2, bgr, face, r)
    lo = eye_openness(cv2, bgr, face, l)
    if ro is None or lo is None:
        return False
    return ro < EYE_CLOSED_THRESHOLD and lo < EYE_CLOSED_THRESHOLD


def frame_eyes_closed(cv2, bgr, faces: list[Face]) -> bool:
    """画面里的人**全都**闭着眼吗 (用户的要求)。

    只要有一张脸没闭 → 就不算 (有人睁着眼看着, 海报就是活的)。
    ⚠️ 判不出来的脸 (侧脸/太小) 也算「没闭」→ 保守, 不拒。
    """
    if not faces:
        return False
    return all(face_eyes_closed(cv2, bgr, f) for f in faces)


def exclude_closed_eye_frames(frames: list[FrameScore]
                              ) -> list[FrameScore]:
    """踢掉「所有人脸都闭着眼」的帧 (2026-12-05)。

    ⚠️ **全被踢光就退回全部** —— 绝不能因为「整段视频都是闭着眼」就一颗
    都不剩 (那会弹出「没有找到合适的人物画面」)。
    """
    kept = [f for f in frames if not f.eyes_closed]
    return kept if kept else list(frames)


def frame_metrics(cv2, bgr, faces: list[Face]
                  ) -> tuple[float, float, float, float, float]:
    """一帧的质量指标 —— **在 `METRIC_WIDTH` 宽的缩略图上算** (2026-12-05)。

    返回 (laplacian 方差, 灰度均值, 灰度标准差, 背景边缘密度, 字幕分)。

    「背景边缘密度」= 主体框**以外**的区域的 Canny 边缘密度 —— 这就是
    「背景不杂乱」的量化。

    ⚠️ 主体框 (`faces`) 是**原图坐标**, 这里要按缩放比例换算到缩略图
    坐标系 —— 否则框会盖错地方, 背景边缘密度就成了「整幅图的边缘密度」。

    「字幕分」也在**这张缩略图**上算 —— 不额外缩放一遍 (缩放 4K → 960
    要 2~3 ms, 白做一遍就白花 2~3 ms)。
    """
    h, w = bgr.shape[:2]
    img = bgr
    sx = 1.0                      # 原图 → 缩略图 的横坐标缩放比
    if w > METRIC_WIDTH:
        sx = METRIC_WIDTH / float(w)
        img = cv2.resize(bgr, (METRIC_WIDTH, max(1, int(round(h * sx)))))
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    sharp = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    bright = float(gray.mean())
    contrast = float(gray.std())
    edges = cv2.Canny(gray, 100, 200)
    if faces:
        subject = max(faces, key=lambda f: f.area)
        bg = edges.copy()
        x0 = max(0, int(subject.x * sx))
        y0 = max(0, int(subject.y * sx))
        x1 = min(edges.shape[1], int((subject.x + subject.w) * sx))
        y1 = min(edges.shape[0], int((subject.y + subject.h) * sx))
        if x1 > x0 and y1 > y0:
            bg[y0:y1, x0:x1] = 0
        total_bg = bg.size - ((x1 - x0) * (y1 - y0))
        clutter = float(bg.sum() / 255.0) / total_bg if total_bg > 0 else 0.0
    else:
        clutter = float(edges.mean())
    return sharp, bright, contrast, clutter, subtitle_score(cv2, img)


def histogram_correlation(prev_small, cur_small) -> float:
    """两帧灰度缩略图的直方图相关性 (0~1)。

    用 `cv2.matchTemplate` 的 TM_CCOEFF_NORMED —— 已经在用 OpenCV,
    不必自己写归一化。
    """
    cv2 = _cv2()
    import numpy as np  # noqa: PLC0415
    a = prev_small.astype(np.float32)
    b = cur_small.astype(np.float32)
    if a.shape != b.shape:
        return 1.0
    try:
        return float(cv2.matchTemplate(b, a, cv2.TM_CCOEFF_NORMED)[0, 0])
    except Exception:
        return 1.0


# ---------------------------------------------------------------------------
# 抽帧 + 处理管线
# ---------------------------------------------------------------------------

def sample_interval_seconds(fps: float, sample_fps: float) -> float:
    """采样间隔 (秒)。

    `sample_fps` 是**每秒采样几帧** (界面上的「采样间隔」其实是这个)。
    """
    if sample_fps <= 0:
        return 1.0
    return 1.0 / sample_fps


def ffmpeg_path() -> str:
    """ffmpeg 的路径 —— 和 `video_core.get_ffmpeg_path` 一个套路。"""
    from video_core import get_ffmpeg_path  # noqa: PLC0415
    return get_ffmpeg_path()


def iter_sampled_frames(video_path: str, sample_fps: float = 2.0,
                        start_seconds: float = 0.0,
                        span_seconds: float | None = None):
    """按 `sample_fps` 采样, 逐帧 yield (BGR ndarray, **绝对**时间戳秒)。

    用 ffmpeg 的 `-vf fps=N` —— 它在**解码时就丢帧**, 比「解全片再丢」
    快得多。而且 ffmpeg 的 seek 精度比 OpenCV 的 VideoCapture 好。

    ⚠️ 用 JPEG 走管道而不是 PNG —— 同样的画质下快得多, 管道也小。

    ⚠️ **流式**读 (2026-12-04): 管道**边下边解**, 不再把整段采样流一次性
    `read()` 进内存。

    以前那个整段读的写法, 内存里常驻的是**整个视频的采样流**:
    一小时 1080p 约 **0.4 GB**、4K 约 **1.8 GB** (实测: 采样帧约
    50~60 KB/帧, 2 fps → 7200 帧/小时)。并行几个 worker 就直接爆内存。
    现在内存里最多只有**一帧**。

    **`start_seconds` / `span_seconds`** (2026-12-05): 只抽视频的中间一段
    (片头片尾没什么可用画面)。用 ffmpeg 的**输入** `-ss` / `-t` 实现 ——
    ffmpeg 直接从那个位置开始读, 连前 15% 的数据都不解码。

    ⚠️ **时间戳是绝对的**: `-ss` 作为输入选项时, ffmpeg 会把输出时间轴
    **重置到 0**, 所以第 k 帧的真实时刻 = `start_seconds + k / sample_fps`。
    (下游 `extract_frame_at` 拿这个时间戳去 seek 原视频 —— 必须是绝对值。)
    """
    import numpy as np  # noqa: PLC0415
    import cv2  # noqa: PLC0415

    cmd = [ffmpeg_path(), '-v', 'quiet']
    if start_seconds > 0:
        cmd += ['-ss', f'{start_seconds:.3f}']
    if span_seconds is not None and span_seconds > 0:
        cmd += ['-t', f'{span_seconds:.3f}']
    cmd += [
        '-i', video_path,
        # ⚠️ **`round=up` 不是可选的** (2026-12-05): fps 滤镜默认
        # `round=near`, 它挑的帧比整秒网格晚 ~0.42 秒 (24fps 下恒定偏
        # 10~12 帧) —— 而 `extract_frame_at` 是按时间戳 seek 的, 挑的是
        # 该时刻**之前**的帧。两者对不上 → **分析和出图的不是同一帧**
        # (海报比被评分的那一帧早 0.4 秒, 快剪处就是另一个镜头)。
        # `round=up` 让采样挑的帧正好等于按同一时间戳 seek 出来的帧 ✓
        '-vf', f'fps={sample_fps}:round=up',
        '-f', 'image2pipe', '-vcodec', 'mjpeg', '-',
    ]
    # ⚠️ **Windows 上要藏起控制台窗口** (2026-12-05): 不藏的话, 每分析
    # 一个视频就闪一个 ffmpeg.exe 黑框 —— 用户报告「开始精选」后弹出
    # **一堆**命令行窗口 (采样每个视频一次 + 每张海报一次)。
    from video_core import no_window_kwargs  # noqa: PLC0415 (惰性: 免得循环导入)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL,
                            **no_window_kwargs())
    # `read1` = 有多少读多少 (不等到凑满 buf); 老版本没有 read1 就退回 read
    reader = proc.stdout
    read_chunk = getattr(reader, 'read1', reader.read)

    index = 0
    buf = bytearray()
    try:
        while True:
            chunk = read_chunk(_STREAM_CHUNK)
            if not chunk:
                break
            buf += chunk
            # 管道里可能一次来了好几帧 —— 全部切出来
            while True:
                j = buf.find(b'\xff\xd9')
                if j < 0:
                    break
                frame = bytes(buf[:j + 2])
                del buf[:j + 2]
                img = cv2.imdecode(np.frombuffer(frame, np.uint8),
                                   cv2.IMREAD_COLOR)
                if img is not None:
                    yield index, start_seconds + index / sample_fps, img
                    index += 1
            if len(buf) > _MAX_FRAME_BYTES:
                raise RuntimeError('ffmpeg 采样流异常 (超过 32MB 仍找不到帧尾)')
    finally:
        # 消费者中途退出 (break / 抛异常) → 关管道, ffmpeg 收到 EPIPE 就退出
        try:
            proc.stdout.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

    if index == 0 and proc.returncode not in (0, None):
        raise RuntimeError(f'ffmpeg 读取失败 (返回码 {proc.returncode}): '
                           f'{video_path}')


def analyze_video(video_path: str, sample_fps: float = 2.0,
                 max_candidates: int = 50,
                 duration_seconds: float | None = None,
                 window: float = SAMPLE_WINDOW,
                 cancel_event=None,
                 exclude_subtitles: bool = False,
                 exclude_closed_eyes: bool = False
                 ) -> tuple[list[FrameScore], list[Track], int, int]:
    """分析一个视频 → (候选帧, 轨迹, 画面宽, 画面高)。

    **阶段1 (粗筛)**: 全采样帧跑检测 + 质量指标 + 场景检测。

    **阶段2 (跟踪)**: 用**所有**有脸的帧建轨迹, 统计「谁出现最久」。

    **阶段3 (选候选)**: 加上「出现时长」的加成后, 按**最终分**取 top
    `max_candidates` 帧。

    ⚠️ **阶段2/3 的顺序是 2026-12-05 改的**: 以前先用「不带时长加成」
    的分取 top 50, 再只用这 50 帧建轨迹 → 「出现最久」的统计只发生在那
    50 帧里, 一个**一直在场但构图/质量分不高**的主体永远选不出来。
    现在轨迹建在**全部**有脸的帧上, 加成算完再切候选。

    **`duration_seconds`** (2026-12-05): 给了时长就**只抽中间 `window`**
    (默认 70% —— 前 15% 是片头、后 15% 是片尾, 基本没有可用画面)。
    不给 (或时长为 0) → 抽全片 (老行为)。

    **`cancel_event`** (2026-12-05): 传一个 `threading.Event` 进来,
    分析途中会被打断 → 抛 `AnalysisCancelled`。

    **`exclude_subtitles`** (2026-12-05): True = 把「字幕分」超线的帧
    从候选池里踢掉 (海报上有字幕很难看)。**全被踢光就退回全部** ——
    绝不能因为「每帧都有字幕」就一颗都不剩。
    扣分那一步 (`frame_score` 里的 `SUBTITLE_PENALTY`) **一直都在**,
    这个开关只是额外把「明显有字幕」的先踢掉。

    **`exclude_closed_eyes`** (2026-12-05): True = 把「画面里的人**全都**
    闭着眼」的帧踢掉 (闭着眼的画面当海报像睡着了)。同样有兜底: 全被踢光
    就退回全部。判不出来的情况 (侧脸 / 脸太小) **不拒**。

    ⚠️ 这两个排除都发生在**轨迹和时长加成之后** → 「谁出现得最久」的
    统计不受影响。
    """
    cv2 = _cv2()
    import numpy as np  # noqa: PLC0415

    start = 0.0
    span = None
    if duration_seconds and duration_seconds > 0 and 0 < window < 1:
        span = duration_seconds * window
        start = (duration_seconds - span) / 2.0

    scored: list[FrameScore] = []
    prev_small = None
    frame_w = frame_h = 0
    portrait = False
    raw_by_index: dict[int, tuple] = {}

    frames_iter = iter_sampled_frames(video_path, sample_fps, start, span)
    try:
        for index, ts, frame in frames_iter:
            # 每 32 帧查一次取消 —— 延迟 ~0.1 秒 (4K), 「停止」立刻响应
            if cancel_event is not None and (index & 0x1F) == 0 \
                    and cancel_event.is_set():
                raise AnalysisCancelled()
            if frame_w == 0:
                frame_h, frame_w = frame.shape[:2]
                # ⚠️ **竖屏用竖屏的构图中心** (2026-12-05): 以前这里一律
                # 按横屏算 (人物海报的「人物在画面中央」判断), 竖屏视频的
                # 主体位置被按错的黄金点打分 —— 而这个分现在直接决定
                # **选哪一帧**, 偏差很实。
                portrait = frame_h > frame_w
            small = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (160, 90))
            corr = 1.0
            if prev_small is not None:
                corr = histogram_correlation(prev_small, small)
            prev_small = small

            faces = detect_faces(frame)
            fs = FrameScore(index=index, timestamp=ts, faces=faces,
                            scene_corr=corr, frame_w=frame_w)
            if faces:
                sharp, bright, contrast, clutter, sub = frame_metrics(
                    cv2, frame, faces)
                fs.sharpness = sharp
                fs.brightness = bright
                fs.contrast = contrast
                fs.clutter = clutter
                fs.subtitle = sub
                fs.subject = max(faces, key=lambda f: f.area)
                # ⚠️ **闭眼检测要在原图上做** (2026-12-05): 检测是在 320
                # 长边的缩略图上跑的, 缩略图里的眼睛只有几个像素, 量不出来。
                fs.eyes_closed = frame_eyes_closed(cv2, frame, faces)
                fs.score = frame_score(fs, frame_w, frame_h, portrait=portrait)
            scored.append(fs)
            if fs.subject is not None:
                raw_by_index[index] = (fs.subject.x, fs.subject.y,
                                       fs.subject.w, fs.subject.h)
    finally:
        # 取消/异常 → 显式关掉生成器 → 管道关闭, ffmpeg 收到 EPIPE 走人
        frames_iter.close()

    # 只保留「不是转场」的帧
    usable = [s for s in scored if s.subject is not None
              and not is_scene_cut(s.scene_corr)]

    # 轨迹建在**全部**有脸的帧上 (不是只有 top 50) —— 「出现最久」才是真的
    tracks = build_tracks(usable, frame_w, raw_by_index, sample_fps)

    # 时长加成 → 按**最终分**取 top N 候选
    weights = duration_weights(usable, tracks)
    for s in usable:
        s.score = frame_score(s, frame_w, frame_h, portrait=portrait,
                              duration_weight=weights.get(s.index, 1.0))

    # ⚠️ **排除在「轨迹 + 时长加成」之后做** (2026-12-05): 这样
    #    「谁出现得最久」的统计**不受影响** —— 被排除的帧照样参与轨迹和
    #    加成, 只是不进最后的候选池。
    #    · 字幕: 扣分那一步 (`frame_score` 里的 SUBTITLE_PENALTY) 一直都在,
    #      这里只是把「明显有字幕」的先踢掉 (界面上的「排除字幕」开关)
    #    · 闭眼: 画面里的人**全都**闭着眼 → 不合格 (界面上的「排除闭眼」)
    #    两者都有兜底: 全被踢光就退回全部 (不能一颗都不剩)
    pool = usable
    if exclude_subtitles:
        pool = exclude_subtitle_frames(pool)
    if exclude_closed_eyes:
        pool = exclude_closed_eye_frames(pool)

    candidates = sorted(pool, key=lambda s: s.score, reverse=True)[:max_candidates]
    candidates.sort(key=lambda s: s.index)

    return candidates, tracks, frame_w, frame_h


def build_tracks(candidates: list[FrameScore], frame_w: int,
                 raw_by_index: dict[int, tuple], sample_fps: float) -> list[Track]:
    """从候选帧建轨迹, 并合并「同一个人」。"""
    tracks: list[Track] = []
    for fs in candidates:
        box = raw_by_index.get(fs.index)
        if box is None:
            continue
        tracks.append(Track(
            frames=[fs.index], timestamps=[fs.timestamp], boxes=[box],
            total_seconds=0.0))
    return merge_tracks(tracks, frame_w)


def extract_frame_at(video_path: str, seconds: float, output_path: str) -> bool:
    """按**原始分辨率**抽一帧存成 **JPEG**。

    和 `video_core.extract_frame` 的区别: 那个会缩到 640px 宽 (给缩略图用),
    这个**不缩放** —— 用户要的是「海报」, 要原图。

    ⚠️ **存成 JPEG, 不是 PNG** (2026-12-05 用户要求): 同样的画面 PNG 大
    好几倍, 而海报是给人看/给人用的。`-q:v 2` = mjpeg 的**高质量**
    (qscale 2~31, 2 最好) —— 肉眼几乎看不出跟 PNG 的差别。
    """
    cmd = [
        ffmpeg_path(), '-y', '-v', 'quiet',
        '-ss', f'{max(0.0, seconds):.3f}',
        '-i', video_path,
        '-frames:v', '1',
        '-c:v', 'mjpeg',
        '-q:v', '2',
        output_path,
    ]
    # ⚠️ **Windows 上要藏起控制台窗口** (2026-12-05) —— 每张海报一个黑框
    from video_core import no_window_kwargs  # noqa: PLC0415 (惰性: 免得循环导入)
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=120,
                                **no_window_kwargs())
    except (subprocess.TimeoutExpired, OSError):
        return False
    return result.returncode == 0 and os.path.exists(output_path)


def poster_filename(base_name: str, index: int) -> str:
    """海报文件名: `{视频名}_best1.jpg`

    ⚠️ **名字要洗过** (2026-12-05): 标题来自 ffprobe 的元数据, 是自由
    文本 —— `AC/DC` 会让输出路径多出一层目录 (写不进去), `12:34` 在
    Windows 上根本非法。洗完的名字跟「查看已有截图」那边对齐。

    ⚠️ **扩展名是 `.jpg`** (2026-12-05 用户要求): 海报最终出图用 JPEG,
    不是 PNG —— 同样的画面 PNG 大好几倍, 而海报是给人看/给人用的。
    """
    from video_core import safe_base_name  # noqa: PLC0415 (惰性: 免得循环导入)
    return f'{safe_base_name(base_name)}_best{index}.jpg'


def poster_dest_for(parent: str) -> str:
    """海报地址 = 父目录 + 固定子目录 poster。

    **只在 win32** 转反斜杠 —— 和 `snapshot_dest_for` 同一个规矩
    (截图地址是 win32 才转, 迁移地址是无条件转; 这里跟截图地址走)。
    """
    path = os.path.join(parent, 'poster')
    return path.replace('/', '\\') if sys.platform == 'win32' else path
