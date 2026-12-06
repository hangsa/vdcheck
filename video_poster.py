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
import json
import math
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from functools import lru_cache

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

#: 主体「脸高占画面高」的合理区间 —— 主体性改判**景别** (2026-12-05)
#:
#: ⚠️ **为什么不用面积占比**: 主体框是**脸框** (`max(faces, key=area)`),
#:    脸框面积在横屏 16:9 下最多只占画面 **42%** —— 「面积上限 50%」永远
#:    达不到 (2026-12-05 那次「75% → 50%」的调整对横屏剧集是**空转**),
#:    而真正在打分的「面积下限 3%」= 脸高 26.7% → **全身/中景全被打死**
#:    (实测: 全身 8% → 主体性 0.33, 怼脸 60% → 1.00)。
#:    景别 (脸高占比) 是**可达的、可解释的**, 且直接对应
#:    「这张海报能不能一眼看出是谁」。
#:
#: ⚠️ **用户 2026-12-05: 「我不需要特写海报」** → 特写档**严惩**
#:    (0.35 / 0.15), 不是轻扣。实测素材里 65% 的脸是特写, 不严惩的话
#:    特写照样会赢。
SUBJECT_MIN_FACE_H_RATIO = 0.08     # 甜区下限: 远景/全身 的分界
SUBJECT_MAX_FACE_H_RATIO = 0.36     # 甜区上限: 超过 = 特写
SUBJECT_SHOT_RAMP = 1.5            # 两头平滑过渡的跨度系数
SUBJECT_SHOT_MIN_FLOOR = 0.80      # 远景/全身 的**下限**分 (不是 0!)
SUBJECT_SHOT_MAX_FLOOR = 0.20      # 特写 (ramp 末端) 的分
SUBJECT_SHOT_HARD_FLOOR = 0.05     # 大特写 (脸占满整幅画面) 时的分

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

#: 同一张海报之间的**最小时间间隔** (秒) —— 2026-12-05
#:
#: ⚠️ 以前去重的第一条判据是「时间差 < 0.5 秒」—— 但采样间隔恒为
#:    `1 / 采样率`, 在 ≤2 帧/秒 下那个分支**永远不触发** (死代码)。
#:    现在改成真正的最小间隔 **3 秒**。
#:
#: ⚠️ **只用于「跨镜头」** —— 同一镜头内由「一个镜头最多一张」管。
DEDUP_MIN_INTERVAL = 3.0

#: 镜头切换的判定门槛 (与上一帧的相关性低于它 = 换镜头了) —— 2026-12-05
#:
#: ⚠️ **只用于「分组」, 不再淘汰帧**。以前 `is_scene_cut` 用 0.7 把
#:    「每个镜头的第一帧」直接丢掉 —— 1 fps 抽样时那恰恰是好画面。
#:
#: 实测: 100 个采样帧会分成 38~62 个「镜头」(剧集 100 秒里真实切换约
#: 15~25 次) → 分得比较碎, 但分组只管「多样性」, 碎了顶多让规则变松。
SHOT_CUT_THRESHOLD = 0.55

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

#: 背景边缘密度的「满分线」 (2026-12-05) —— 背景里 5% 的像素是边缘就算满分乱
#:
#: ⚠️ **原来 30, 差了两个数量级** —— 实测的原始密度是 **0.000~0.084**
#:    (5% 分位 0.005 / 中位 0.029 / 95% 分位 0.063) → 除以 30 → 得分永远
#:    是 0.997~1.000 → **这一项从不对任何帧做区分**, 「画面干净」这个
#:    需求**等于没做**。改成 0.05 之后, 带系统提示框/水印那种画面
#:    干净分直接掉到 0。
CLUTTER_DENSITY_LIMIT = 0.05

#: 打分的各项权重 (2026-12-05) —— 收进字典, 便于按评测集调整
#:
#: ⚠️ **干净度 0.10 → 0.20**: 除数修好之后它才真的有区分度, 而「画面干净」
#:    是用户的 5 条硬需求之一 → 权重必须给够。
#: ⚠️ **对比度 0.10 → 0.05 / 亮度 0.15 → 0.10**: 实测这两个分项几乎恒为高分
#:    (对比度 0.60~1.00), 区分度弱 → 把权重让给更有用的项。
SCORE_WEIGHTS = {
    'subject':     0.30,
    'sharpness':   0.20,
    'composition': 0.15,
    'brightness':  0.10,
    'contrast':    0.05,
    'cleanliness': 0.20,
}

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

#: 字幕兜底时, 保留「最低分 + 这个余量」以内的帧 —— 2026-12-05
#:
#: ⚠️ 兜底从「退回全部」改成「退回最不坏的一批」: 全被排除时, 保留字幕分
#:    最低的那几帧 (而不是全部), 并给它们打 `subtitle_suspect` 标记。
SUBTITLE_FALLBACK_MARGIN = 0.15

#: 打分时按字幕分**扣**多少 (加性, 最多扣这么多)
#:
#: ⚠️ 用**加性**不用乘法 —— 乘法会被末尾的 clamp 吃掉 (跟「时长加成」
#: 那个问题一样: 好的帧都顶到 1.0, 乘什么都还是 1.0)。
#: ⚠️ 2026-12-05: 0.30 → 0.35 (评分函数不再截断上限后, 扣分才真正有效)
SUBTITLE_PENALTY = 0.35

#: 「这个人出现了多久」的加成 (加性, 最多加这么多) —— 2026-12-05
#:
#: ⚠️ **原来是「乘 1.0~1.5」** —— 而总分最后 `min(1.0, …)`, 加权和的理论
#:    上限又正好是 1.00 → **加成只在质量分 < 0.667 时才有效** (质量越好
#:    加成越没用)。改成**加性**之后, 对所有帧**等效**生效。
DURATION_BONUS = 0.12

#: 转场/运镜的**软**惩罚 (2026-12-05)
#:
#: ⚠️ **原来是「硬过滤掉」** (`is_scene_cut`) → 1 fps 抽样时, 每个镜头的
#:    第一帧都会被扔掉 (那恰恰是好画面)。现在只**扣分**, 不淘汰。
TRANSITION_PENALTY = 0.10

#: **侧脸**的判定与惩罚 (2026-12-05)
#:
#: 两个信号 (都只用 YuNet 的 5 个关键点, 与分辨率无关):
#:
#: 1. **眼距 / 脸框宽度** —— 脸转过去时两只眼在画面上越靠越近。
#:    正脸约 0.33~0.50, 侧脸约 0.15。
#: 2. **鼻-嘴距 / 眼距** —— 侧脸时鼻子和嘴在画面上被拉得很开。
#:
#: 实测 (3 段真实剧集素材, 用户逐张看过):
#:
#: | | 用户标「质量不佳」的两张侧脸 | 用户说「尚可」的 |
#: |---|---|---|
#: | 眼距/脸宽 | **0.15 / 0.16** | ≥ 0.28 |
#: | 鼻-嘴距/眼距 | **2.39 / 2.38** | ≤ 1.09 |
#:
#: → 两个信号**合并**取更严重的那个 (分得都干净, 互为保险)。
#:
#: ⚠️ 侧脸当海报不好看 —— 认不出是谁, 而且五官会变形。
PROFILE_EYE_RATIO_MAX = 0.28    # 眼距/脸宽 高于它 = 正脸, 不扣分
PROFILE_EYE_RATIO_MIN = 0.18    # 低于它 = 完全侧过去
PROFILE_NOSE_MOUTH_MIN = 1.40   # 鼻-嘴距/眼距 高于它 = 侧过去了
PROFILE_NOSE_MOUTH_MAX = 2.20   # 达到它 = 扣满
PROFILE_PENALTY = 0.25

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

#: 闭眼的**相对**下限: 睁度低于「此人自己 90 分位」的 35% 也算闭眼 —— 2026-12-05
#:
#: ⚠️ **为什么要有相对下限**: 天生小眼睛 / 半闭眼 / 常戴眼镜的人, 绝对
#:    睁度可能只有 0.02~0.03 → 固定阈值 0.04 会**天天误拒**他们。
#:    用「这个人自己在整段视频里睁得最大的那会儿」做参照, 才公平。
#:    样本太少 (< 10 帧) 的轨迹只绝对阈值 (p90 不可靠)。
EYE_RELATIVE_RATIO = 0.35

#: ---------------------------------------------------------------------------
# 精筛阶段 (2026-12-05) —— 候选邻域**加密重采样**
#: ---------------------------------------------------------------------------
#: ⚠️ **为什么要有这一层**: 粗筛只有 1 帧/秒, 而**字幕是间歇出现的**
#:    (一两句台词两三秒), **眨眼只有 100~400 毫秒** → 1 fps 根本看不见
#:    那些「干净的间隙」。实测: 同一时刻 ±1 秒的窗口里用 8 fps 重采样,
#:    无字幕的帧比 1 fps 时**多 6~16 倍**。
#:
#: ⚠️ 也顺带解决「转瞬即逝的运动模糊」—— 同一时刻前后几帧里挑一张
#:    没有东西飞过去的。
FINE_SPAN_SECONDS = 1.0       # 候选 ± 多少秒
FINE_FPS = 8.0                # 邻域内的采样率 (帧/秒)
FINE_CANDIDATES = 12          # 做精筛的候选个数 (多了就慢)
FINE_DETECT_SIZE = 640        # 精筛时的检测尺寸 (粗筛是 320)
FINE_MIN_FACE_RATIO = 0.05    # 脸高小于画面高的 5% → 升到 640 重检
FINE_UNSTABLE_PENALTY = 0.10  # 邻域里「跟前后都不像」的帧 (叠影) 的扣分
#: 跟前后邻帧的差异都要**超过**它, 才算「叠影/溶帧」 (2026-12-06)
#:
#: ⚠️ **为什么要「都」超过**: 镜头切换时, 新镜头的第一帧只跟**一个**邻帧
#:    不同 (另一个还是同镜头) → 差值取 min → 不算叠影 ✓;
#:    溶帧/叠影是**两边都**不像 → 才该扣分。
FINE_UNSTABLE_THRESHOLD = 0.20
FINE_JPEG_QUALITY = 95        # 精筛选中的帧存成 JPEG 的质量 (给海报用)

#: 构图的两条附加检查 (2026-12-06)
#: 脸框**被画面边缘截断** —— 脸缺了一块, 当海报认不出是谁
FACE_CUT_MARGIN_FRAC = 0.01   # 离边缘小于 1% 就算「贴着边」
FACE_CUT_PENALTY = 0.15
#: 头顶**留白过多** —— 人站在画面下三分之一, 上半张全是空的
HEADROOM_MAX = 0.12           # 头顶留白超过画面高的 12% 才开始扣
HEADROOM_PENALTY = 0.05

#: ---------------------------------------------------------------------------
# 黑边 (letterbox) 处理 (2026-12-05, Phase 3)
#: ---------------------------------------------------------------------------
#: ---------------------------------------------------------------------------
# 源素材的规格 (2026-12-05, Phase 3) —— 决定 ffmpeg 怎么抽帧
#: ---------------------------------------------------------------------------
#: HDR 的色彩传输标识 (PQ / HLG) —— 这两种直接转 JPEG 会**发灰**
HDR_TRANSFERS = ('smpte2084', 'arib-std-b67')


@dataclass
class VideoMeta:
    """视频的「规格」信息 —— 决定 ffmpeg 抽帧时加什么滤镜 (2026-12-05)。

    实测的 9 段素材: `start_time` 全是 0、都是 progressive、都是 bt709
    → 这些分支平时**一个都不走**。但真实素材里三种都常见。
    """
    start_time: float = 0.0      # 容器的起始时间 (秒) —— 帧对齐要用
    sar_num: int = 1             # 像素宽高比 (非方形像素的「拉伸」源)
    sar_den: int = 1
    interlaced: bool = False     # 隔行 → 要 yadif 去梳齿
    hdr: bool = False            # HDR → 要 tone-map, 否则发灰
    width: int = 0               # 画面宽 (像素) —— 黑边检测要拿它做校验
    height: int = 0              # 画面高 (像素)

    @property
    def sar(self) -> float:
        return float(self.sar_num) / float(self.sar_den or 1)


def probe_video_meta(video_path: str) -> VideoMeta:
    """读视频的规格 (起始时间 / SAR / 隔行 / HDR / 画面尺寸)。"""
    meta = VideoMeta()
    from video_core import get_ffprobe_path, no_window_kwargs  # noqa: PLC0415 (惰性)
    try:
        proc = subprocess.run(
            [get_ffprobe_path(), '-v', 'quiet', '-print_format', 'json',
             '-show_format', '-show_streams', video_path],
            capture_output=True, timeout=30, **no_window_kwargs())
        data = json.loads(proc.stdout)
    except Exception:                                   # noqa: BLE001
        return meta
    fmt = data.get('format') or {}
    try:
        meta.start_time = float(fmt.get('start_time', 0.0) or 0.0)
    except (TypeError, ValueError):
        meta.start_time = 0.0
    for st in data.get('streams') or []:
        if st.get('codec_type') != 'video':
            continue
        try:
            meta.width = int(st.get('width') or 0)
            meta.height = int(st.get('height') or 0)
        except (TypeError, ValueError):
            pass
        fo = (st.get('field_order') or '').lower()
        meta.interlaced = fo in ('tt', 'bb', 'tb', 'bt', 'interlaced')
        if (st.get('color_transfer') or '').lower() in HDR_TRANSFERS:
            meta.hdr = True
        sar = st.get('sample_aspect_ratio') or '1:1'
        try:
            num, den = sar.split(':')
            meta.sar_num, meta.sar_den = int(num), int(den)
        except (ValueError, AttributeError):
            pass
        break
    return meta


@lru_cache(maxsize=1)
def _ffmpeg_filters() -> frozenset:
    """这个 ffmpeg **有哪些滤镜** (查一次, 缓存)。

    ⚠️ HDR 调色要用 `zscale`, 它需要 libzimg —— **打包的 ffmpeg 不一定
    有**。没有就得换个方案, 再没有就干脆不调色 (画面会发灰, 但不会崩)。
    """
    try:
        from video_core import no_window_kwargs  # noqa: PLC0415 (惰性)
        proc = subprocess.run(
            [ffmpeg_path(), '-hide_banner', '-filters'],
            capture_output=True, timeout=30, **no_window_kwargs())
    except Exception:                                   # noqa: BLE001
        return frozenset()
    names = set()
    for line in proc.stdout.decode('utf-8', 'replace').splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        flags, name = parts[0], parts[1]
        # 第 1 列是标志位 (T/S/C/.), 第 2 列才是滤镜名
        # (例: '.S tonemap   V->V   Conversion to/from different dynamic ranges.')
        if set(flags) <= set('TSC.|'):
            names.add(name)
    return frozenset(names)


def _hdr_filter() -> str:
    """HDR → SDR 的滤镜链 (按这个 ffmpeg 支持什么来挑)。"""
    have = _ffmpeg_filters()
    if 'zscale' in have:
        return ('zscale=t=linear:npl=100,format=gbrpf32le,'
                'zscale=p=bt709,tonemap=tonemap=hable:desat=0,'
                'zscale=t=bt709:m=bt709:r=tv,format=yuv420p')
    if 'tonemap' in have:
        return 'format=gbrpf32le,tonemap=tonemap=hable:desat=0,format=yuv420p'
    return ''          # 没有调色能力 → 不调 (会发灰, 但不崩)


def _sample_filters(sample_fps: float, meta: VideoMeta | None) -> str:
    """抽帧的滤镜链 —— 按素材规格拼 (2026-12-05)。

    顺序: 隔行去梳齿 → HDR 调色 → 方形像素 → 时间重采样。
    ⚠️ `fps=…:round=up` **必须最后** (见 `iter_sampled_frames` 的注释)。
    """
    parts: list[str] = []
    if meta is not None:
        if meta.interlaced:
            parts.append('yadif')          # 梳齿会污染清晰度和干净度
        if meta.hdr:
            _hdr = _hdr_filter()
            if _hdr:
                parts.append(_hdr)
        if abs(meta.sar - 1.0) > 1e-3:
            # 非方形像素 (拉伸源) → 先按 SAR 拉宽, 再标记为方形像素
            parts.append(f'scale=iw*{meta.sar:.6f}:ih,setsar=1')
    parts.append(f'fps={sample_fps}:round=up')
    return ','.join(parts)


#: cropdetect 的参数: limit (多暗算黑边) / round (取整到几倍) / reset
#: ⚠️ **round=2, 不是默认的 16** —— cropdetect 会把检出的尺寸**取整到
#:    round 的倍数**: round=16 时, 一个**没有黑边**的 640x360 视频会被
#:    报成 640x352 (少 8 像素) → 白白裁掉一条边。round=2 就没有这问题。
BLACKBAR_DETECT = 'cropdetect=24:2:0'
#: cropdetect 探多少帧 (够找准黑边就行, 不用看完)
BLACKBAR_PROBE_FRAMES = 200
#: 检出来的区域至少要占这么大比例才认 (否则当成「没有黑边」)
BLACKBAR_MIN_RATIO = 0.40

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
class ContentRect:
    """**有效画面**区域 (去掉黑边) —— 2026-12-05 (Phase 3)。

    电影/电视剧源常带黑边 (实测: 上下各 140 像素, 占画面高度 **26%**)。
    ⚠️ 不处理的话, **四个判据全都会偏**:

    - **亮度/对比度**: 黑边把均值拉低 → 亮度分被压
    - **背景边缘密度**: 黑边里没有边缘 → 密度被稀释 → 干净分被抬高
    - **景别** (脸高/画面高): 分母是整幅 → **脸显得比实际小 26%**
    - **构图中心**: 黄金分割点按整幅算 → 黑边不对称时人不在中心

    `w`/`h` 为 0 = 没检测到黑边, 用整幅。
    """
    x: int = 0
    y: int = 0
    w: int = 0
    h: int = 0

    @property
    def valid(self) -> bool:
        return self.w > 0 and self.h > 0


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
    #: **镜头编号** (2026-12-05) —— `build_shots` 写的。
    #: 用来做「一个镜头最多出一张」的多样性控制。
    shot_id: int = 0
    #: 主体**两只眼睛里更闭的那只**的睁度 (0~1, 越小越闭) —— 2026-12-05。
    #: `None` = 判不出来 (侧脸/太小/没关键点)。
    eye_openness: float | None = None
    #: 这一帧是不是**兜底选出来的** (可能带字幕) —— 2026-12-05。
    #: 界面用它打「可能含字幕」角标。
    subtitle_suspect: bool = False
    #: 精筛阶段选中的那一帧的 **JPEG 字节** (2026-12-05) ——
    #: 有它就能**直接写盘**, 不用再按时间戳 re-seek 抽一遍
    #: (那样抽出来的可能不是被评分的那一帧)。
    jpeg: bytes | None = None
    #: 这一帧的「出现时长」归一值 (0~1) —— 精筛阶段从粗筛候选继承过来。
    duration_norm: float = 0.0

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

def build_shots(frames: list[FrameScore]) -> None:
    """就地给每一帧写 `shot_id` —— **镜头分组** (2026-12-05)。

    与上一帧的相关性 < `SHOT_CUT_THRESHOLD` → 开一个新镜头。

    ⚠️ **必须在「全部采样帧」上调用, 不是在候选池上**:
       候选是稀疏的 (散布在时间轴上), 中间那些「切换点」根本不在池子里
       → 整段被算成 1 个镜头 → 「一个镜头最多一张」把候选池压到只剩 1 张
       → **每个视频只出 1 张海报** (实测踩过)。

    ⚠️ **不再用它淘汰帧** —— 以前 `is_scene_cut` 把「每个镜头的第一帧」
       直接丢掉, 而 1 fps 抽样时那恰恰是好画面。现在只用来**分组**
       (去重时「一个镜头最多出一张」)。
    """
    shot = 0
    for i, fs in enumerate(frames):
        if i > 0 and (fs.scene_corr or 1.0) < SHOT_CUT_THRESHOLD:
            shot += 1
        fs.shot_id = shot


def diversify_by_shot(frames: list[FrameScore]) -> list[FrameScore]:
    """**一个镜头只留最好的一帧** —— 候选池层面的多样性 (2026-12-05)。

    ⚠️ **必须在切 `max_candidates` 之前做**: 不然 top-50 会全被同一个场景
       占满 (剧集里一个长对话场景就是几十帧) → 后面「一个镜头最多一张」
       把结果压到只剩 1 张。

    ⚠️ 这一层**只按镜头**分, 不看主体位置 —— 不同镜头里同样居中的脸
       是**不同的画面**, 不该被当成重复。
    """
    best: dict[int, FrameScore] = {}
    for fs in frames:
        cur = best.get(fs.shot_id)
        if cur is None or fs.score > cur.score:
            best[fs.shot_id] = fs
    return list(best.values())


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
    """干净度分 (0~1): 背景边缘密度越低越干净 (这里直接返回「不杂乱」)。

    ⚠️ **分母 2026-12-05 从 30 改成 0.05** —— 原来的 30 **差了两个数量级**:
    实测的原始背景边缘密度是 **0.000~0.084** (5% 分位 0.005 / 中位 0.029 /
    95% 分位 0.063), 除以 30 → 得分永远是 **0.997~1.000** → 这一项
    **从不对任何帧做区分**, 「画面干净」这个需求**等于没做**。

    改成 0.05 (实测 95% 分位 = 0.063) 之后, 得分在 0.4~0.9 之间真的分开了,
    而且**带系统提示框/水印那种画面直接掉到 0**。
    """
    return max(0.0, 1.0 - min(1.0,
                              background_edge_density / CLUTTER_DENSITY_LIMIT))


def _smoothstep(t: float) -> float:
    """经典 smoothstep: 0~1 → 0~1, **两端斜率都是 0**。

    用它做过渡 → 曲线在两端是「平着接上去」的, 不会有折角。
    """
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def shot_score(face_h_ratio: float) -> float:
    """景别分 (0~1): 脸高占画面高的比例 → 「这张海报能不能看出是谁」。

    分段 (全部用 smoothstep, **每个接缝斜率都是 0** → C¹ 连续)。
    ⚠️ 下表的具体数字**由常量算出来** —— 改常量时这张表要跟着改
    (接缝 = `SUBJECT_MIN_FACE_H_RATIO` / `SUBJECT_MAX_FACE_H_RATIO`,
     斜坡宽度 = `SUBJECT_SHOT_RAMP` 倍):

    | 脸高占比 r | 区间 | 景别分 |
    |---|---|---|
    | 0 → 0.0533 | 尾段 | 0 → 0.80 |
    | 0.0533 → 0.08 | 斜坡 | 0.80 → 1.00 |
    | **0.08 → 0.36** | **甜区** | **1.00** |
    | 0.36 → 0.54 | 斜坡 | 1.00 → 0.20 |
    | 0.54 → 1.0 | 尾段 | 0.20 → 0.05 |

    ⚠️ 下限**不是 0** —— 全身/远景是**合法的海报**, 不该打死 (旧实现给
    它 0.31, 现在给 `SUBJECT_SHOT_MIN_FLOOR` = 0.80)。
    ⚠️ **特写严惩** (用户 2026-12-05: 「不需要特写海报」) → 特写最多
       `SUBJECT_SHOT_MAX_FLOOR` = 0.20, 大特写只有
       `SUBJECT_SHOT_HARD_FLOOR` = 0.05。
    """
    r = max(0.0, float(face_h_ratio))
    lo = SUBJECT_MIN_FACE_H_RATIO
    hi = SUBJECT_MAX_FACE_H_RATIO
    ramp_lo = lo / SUBJECT_SHOT_RAMP
    ramp_hi = hi * SUBJECT_SHOT_RAMP
    if r <= 0.0:
        return 0.0
    if r < lo:
        if r <= ramp_lo:
            return SUBJECT_SHOT_MIN_FLOOR * _smoothstep(r / ramp_lo)
        t = (r - ramp_lo) / (lo - ramp_lo)
        return SUBJECT_SHOT_MIN_FLOOR + (1.0 - SUBJECT_SHOT_MIN_FLOOR) * _smoothstep(t)
    if r <= hi:
        return 1.0
    if r <= ramp_hi:
        t = (r - hi) / (ramp_hi - hi)
        return 1.0 - (1.0 - SUBJECT_SHOT_MAX_FLOOR) * _smoothstep(t)
    t = min(1.0, (r - ramp_hi) / max(1e-6, 1.0 - ramp_hi))
    return SUBJECT_SHOT_MAX_FLOOR + (SUBJECT_SHOT_HARD_FLOOR - SUBJECT_SHOT_MAX_FLOOR) * _smoothstep(t)


def profile_score(face: Face | None) -> float:
    """侧脸程度 (0~1): 1 = 完全侧过去 (2026-12-05)。

    用两个只用 YuNet 关键点的信号 (与分辨率无关):

    1. **眼距 / 脸框宽度** —— 脸转过去时两只眼在画面上越靠越近
       (正脸 0.33~0.50, 侧脸 ~0.15)
    2. **鼻-嘴距 / 眼距** —— 侧脸时鼻子和嘴在画面上被拉得很开
       (正脸 ≤ 1.09, 侧脸 ~2.38)

    实测 (3 段真实剧集素材, 用户逐张看过): 两个信号**都**把用户标为
    「质量不佳」的两张侧脸跟「尚可」的那些分得干干净净 → **合并**取
    更严重的那个。

    ⚠️ 判不出来 (没关键点) → 0 (不扣分, 保守)。
    """
    if face is None or not face.landmarks or len(face.landmarks) < 5:
        return 0.0
    if face.w <= 0:
        return 0.0
    r, l, nose, m1, m2 = face.landmarks[:5]
    eye_dist = math.hypot(r[0] - l[0], r[1] - l[1])
    if eye_dist <= 0:
        return 0.0

    # 信号 1: 眼距 / 脸宽
    eye_ratio = eye_dist / float(face.w)
    if eye_ratio >= PROFILE_EYE_RATIO_MAX:
        a = 0.0
    elif eye_ratio <= PROFILE_EYE_RATIO_MIN:
        a = 1.0
    else:
        a = ((PROFILE_EYE_RATIO_MAX - eye_ratio)
             / (PROFILE_EYE_RATIO_MAX - PROFILE_EYE_RATIO_MIN))

    # 信号 2: 鼻-嘴距 / 眼距
    mouth_mid = ((m1[0] + m2[0]) / 2.0, (m1[1] + m2[1]) / 2.0)
    nm = math.hypot(nose[0] - mouth_mid[0], nose[1] - mouth_mid[1]) / eye_dist
    if nm <= PROFILE_NOSE_MOUTH_MIN:
        b = 0.0
    elif nm >= PROFILE_NOSE_MOUTH_MAX:
        b = 1.0
    else:
        b = ((nm - PROFILE_NOSE_MOUTH_MIN)
             / (PROFILE_NOSE_MOUTH_MAX - PROFILE_NOSE_MOUTH_MIN))

    return max(a, b)


def face_cut_ratio(face: Face | None, frame_w: int, frame_h: int,
                   rect: ContentRect | None = None) -> float:
    """脸框**被画面边缘截断**的程度 (0~1) —— 2026-12-06。

    脸缺了一块 → 当海报认不出是谁 → 该扣分。

    判据: 脸框四条边里**最小**的一条到画面边缘的距离 < 画面尺寸的
    `FACE_CUT_MARGIN_FRAC` (1%) → 算「贴着边」。
    """
    if face is None:
        return 0.0
    x0 = rect.x if (rect is not None and rect.valid) else 0
    y0 = rect.y if (rect is not None and rect.valid) else 0
    w = rect.w if (rect is not None and rect.valid) else frame_w
    h = rect.h if (rect is not None and rect.valid) else frame_h
    if w <= 0 or h <= 0:
        return 0.0
    margins = (face.x - x0, (x0 + w) - (face.x + face.w),
               face.y - y0, (y0 + h) - (face.y + face.h))
    m = min(margins)
    lim_x = w * FACE_CUT_MARGIN_FRAC
    lim_y = h * FACE_CUT_MARGIN_FRAC
    # 哪条边最近就用哪条边的阈值
    lim = lim_x if abs(m - margins[0]) == abs(m - margins[1]) else lim_y
    if m >= lim:
        return 0.0
    return max(0.0, 1.0 - m / max(1e-6, lim))


def headroom_ratio(face: Face | None, frame_h: int,
                    rect: ContentRect | None = None) -> float:
    """头顶**留白过多**的程度 (0~1) —— 2026-12-06。

    人站在画面偏下 → 上半张全是空的 → 海报构图不舒服。
    """
    if face is None:
        return 0.0
    y0 = rect.y if (rect is not None and rect.valid) else 0
    h = rect.h if (rect is not None and rect.valid) else frame_h
    if h <= 0:
        return 0.0
    gap = (face.y - y0) / float(h)
    if gap <= HEADROOM_MAX:
        return 0.0
    return max(0.0, min(1.0, (gap - HEADROOM_MAX) / max(1e-6, 1.0 - HEADROOM_MAX)))


def subject_score(face: Face | None, frame_h: int, n_faces: int,
                  rect: ContentRect | None = None) -> float:
    """主体性分 (0~1)。

    - 没人脸 → 0
    - **景别** (脸高占画面高) 在甜区 → 满分, 超出就打折 (两头都是**平滑**过渡)
    - 1~2 张脸最佳 (用户要「一个或者两个」)

    ⚠️ **2026-12-05 改判据**: 原来是「脸框**面积**占比」, 而脸框面积在
    横屏下最多只占画面 42% → 上限够不到、下限把全身打死。现在判**景别**。
    ⚠️ **签名变了**: 去掉了 `frame_w` (面积占比不再需要它)。

    ⚠️ **`rect` = 有效画面区域** (2026-12-05, Phase 3): 景别的分母要用
    **有效画面高度** —— 有黑边时脸其实占画面的 26% 那么多, 按整幅算会
    **低估 26%** (把胸像误判成远景)。
    """
    if face is None or frame_h <= 0:
        return 0.0
    content_h = rect.h if (rect is not None and rect.valid) else frame_h
    if content_h <= 0:
        content_h = frame_h
    shot = shot_score(face.h / float(content_h))
    if n_faces <= 0:
        count_part = 0.0
    elif n_faces <= 2:
        count_part = 1.0
    else:
        count_part = max(0.0, 1.0 - (n_faces - 2) * 0.25)
    return shot * 0.7 + count_part * 0.3


def frame_score(fs: FrameScore, frame_w: int, frame_h: int,
                portrait: bool = False, duration_norm: float = 0.0,
                rect: ContentRect | None = None) -> float:
    """给一帧打总分。

    权重见 `SCORE_WEIGHTS` (主体性 0.30 / 清晰度 0.20 / 构图 0.15 /
    亮度 0.10 / 对比度 0.05 / 干净度 0.20)。

    ⚠️ **上限不截断** (2026-12-05) —— 原来最后 `min(1.0, …)`, 而加权和的
    理论上限**正好是 1.00** → 「时长加成」和「字幕扣分」**双双被吃掉**
    (加成只在质量分 < 0.667 时有效; 满分帧上字幕扣分被压成 0)。
    现在只截**下限** (分数不会小于 0), 上限留给加成。

    ⚠️ `duration_norm` 是 0~1 的**归一化**时长 (旧参数 `duration_weight`
    是 1.0~1.5 的乘数) —— 参数**改名**, 含义不同, 旧调用必须改。
    """
    if fs.subject is None:
        return 0.0
    # ⚠️ **构图中心按「有效画面」算** (2026-12-05, Phase 3) —— 有黑边时,
    #    整幅的中心不是画面的中心 (黑边不对称时人看着是偏的)。
    if rect is not None and rect.valid:
        cx_ratio = (fs.subject.cx - rect.x) / float(rect.w)
        cy_ratio = (fs.subject.cy - rect.y) / float(rect.h)
    else:
        cx_ratio = fs.subject.cx / frame_w if frame_w else 0.5
        cy_ratio = fs.subject.cy / frame_h if frame_h else 0.5
    sub = subject_score(fs.subject, frame_h, fs.n_faces, rect)
    comp = composition_score(cx_ratio, cy_ratio, portrait)
    sharp = sharpness_score(fs.sharpness)
    bright = brightness_score(fs.brightness)
    contr = contrast_score(fs.contrast)
    clean = clutter_score(fs.clutter)

    total = (SCORE_WEIGHTS['subject'] * sub
             + SCORE_WEIGHTS['sharpness'] * sharp
             + SCORE_WEIGHTS['composition'] * comp
             + SCORE_WEIGHTS['brightness'] * bright
             + SCORE_WEIGHTS['contrast'] * contr
             + SCORE_WEIGHTS['cleanliness'] * clean)
    # ⚠️ **有字幕 → 扣分** (2026-12-05): 海报上带字幕很难看。
    # 用**加性**扣分, 不用乘法 —— 乘法的效果会被上限截断吃掉。
    total -= SUBTITLE_PENALTY * (fs.subtitle or 0.0)
    # 出现时间越久 → 越可能是「主要人物」→ **加性**加成 (最多 +0.12)
    total += DURATION_BONUS * max(0.0, min(1.0, duration_norm))
    # 转场/运镜 → 软惩罚 (原来是把帧**直接丢掉**, 见 `TRANSITION_PENALTY`)
    total -= TRANSITION_PENALTY * max(0.0, 1.0 - (fs.scene_corr or 1.0))
    # 侧脸 → 扣分 (2026-12-05): 侧脸当海报认不出是谁
    total -= PROFILE_PENALTY * profile_score(fs.subject)
    # ⚠️ **构图的两条附加检查** (2026-12-06): 脸被画面边缘截断 / 头顶留白过多
    total -= FACE_CUT_PENALTY * face_cut_ratio(fs.subject, frame_w, frame_h, rect)
    total -= HEADROOM_PENALTY * headroom_ratio(fs.subject, frame_h, rect)
    return max(0.0, total)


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


def duration_norm(frames: list[FrameScore],
                  tracks: list[Track]) -> dict[int, float]:
    """每一帧 → 「它那个人出现得有多久」的**归一化**时长 (0.0 ~ 1.0)。

    ⚠️ **2026-12-05 改名 + 改语义**: 以前叫 `duration_weights`, 返回
    1.0~1.5 的**乘数**。那个乘数会被 `frame_score` 末尾的 `min(1.0, …)`
    吃掉 —— 加权和对的理论上限正好是 1.00 → **加成只在质量分 < 0.667 时
    才有效** (质量越好加成越没用)。现在返回 0~1, 由 `frame_score` 当
    **加项**用 (`DURATION_BONUS`)。

    帧属于哪条轨迹: **精确**映射 (轨迹就是用这些帧建的) —— 找不到就退
    化成「时间最近的那条」。两种算法结果一致 (一条轨迹里的那个时间戳
    离它自己最近, 距离 0)。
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
            out[fs.index] = max(0.0, min(
                1.0, track_seconds.get(tid, 0.0) / max_seconds))
        else:
            out[fs.index] = 0.0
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


def frames_similar(a: FrameScore, b: FrameScore,
                    min_interval: float = DEDUP_MIN_INTERVAL) -> bool:
    """两帧是不是「几乎一样」 (用来去重)。

    用主体框的位置 + 面积 + 时间戳来判 —— 比像素哈希便宜得多,
    而且对「同一个镜头里相邻采样帧」足够准。

    ⚠️ **位移阈值是在统一坐标系里算的** (2026-12-05): 两个主体的中心
    先换算到 `METRIC_WIDTH` 宽的画布, 再比 `DEDUP_METRIC_PX`。
    以前是直接比**原始像素**的 40px → 同一个阈值在 720p / 1080p / 4K 下
    含义完全不同 (见 `DEDUP_METRIC_PX` 的注释) → 「最多 N 张」在 4K 下
    容易凑满、720p 下不容易。

    ⚠️ **2026-12-05: 删掉了旧的「时间差 < 0.5 秒」分支** —— 采样间隔恒为
    `1 / 采样率`, 在 ≤2 帧/秒 下那个分支**永远不触发** (死代码)。
    现在用 `DEDUP_MIN_INTERVAL` (3 秒) 当**真正的**最小间隔。

    ⚠️ **跨镜头时不要用这条** —— 不同镜头里同样居中的脸是**不同的画面**,
    几何判据会把好画面白白扔掉 (实测: 8 个候选里 6 个是同一张脸的不同
    镜头)。跨镜头只查时间间隔。
    """
    if a.subject is None or b.subject is None:
        return False
    if abs(a.timestamp - b.timestamp) < min_interval:
        return True
    ax, ay = metric_center(a.subject, a.frame_w)
    bx, by = metric_center(b.subject, b.frame_w)
    if abs(ax - bx) > DEDUP_METRIC_PX or abs(ay - by) > DEDUP_METRIC_PX:
        return False
    ra = max(1, a.subject.area)
    rb = max(1, b.subject.area)
    ratio = max(ra, rb) / float(min(ra, rb))
    return ratio <= 1.35


def _too_close(a: FrameScore, b: FrameScore,
               min_interval: float = DEDUP_MIN_INTERVAL) -> bool:
    """两帧是不是「太像了, 不该同时出」。

    ⚠️ **跨镜头时只用时间间隔** —— 不同镜头里同样居中的脸是**不同的画面**,
    几何判据 (主体位移 + 面积比) 会把好画面白白扔掉 (实测: 8 个候选里
    6 个是同一张脸的不同镜头)。几何判据只在**同一镜头内**用。
    """
    if a.shot_id == b.shot_id:
        return frames_similar(a, b, min_interval)
    return abs(a.timestamp - b.timestamp) < min_interval


def select_best(scored: list[FrameScore], limit: int = 3,
                track_of: dict[int, int] | None = None,
                track_seconds: dict[int, float] | None = None,
                max_seconds: float = 0.0) -> list[FrameScore]:
    """从候选里挑出最好的 N 帧。

    ⚠️ `track_of` / `track_seconds` / `max_seconds` 这三个参数**没有用到**
    (时长加权早在 `analyze_video` 里就做完了, 分数已经是加权后的) ——
    留着是为了不打破调用方, 别照着它们的说明理解这个函数。

    ⚠️ **镜头多样性已经在候选池那一层做掉了** (`diversify_by_shot`) ——
    这里只做「时间间隔 + 主体位置」的几何去重, 而且**跨镜头只查时间间隔**。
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
        if any(_too_close(cand, c) for c in chosen):
            continue
        chosen.append(cand)
    chosen.sort(key=lambda s: s.timestamp)
    return chosen


# ---------------------------------------------------------------------------
# 需要 OpenCV 的部分: 抽帧 / 检测 / 质量指标
# ---------------------------------------------------------------------------

def _detect_faces_yunet(cv2, bgr, size: int | None = None) -> list[Face]:
    """用 YuNet 检测人脸 (支持侧脸)。

    送**缩略图**进去 —— 320×320 实测 356 帧/秒, 而人脸在 1080p 里
    通常远大于 10×10, 缩略后仍在 YuNet 的检测范围内。

    `size` = 送检的长边 (默认 `YUNET_INPUT_SIZE` = 320)。精筛阶段会用
    640 重检 (小脸在 320 下检不到) —— **同一个 net 实例就行**, 检测时
    `setInputSize` 会改尺寸。
    """
    import numpy as np  # noqa: PLC0415

    size = int(size or YUNET_INPUT_SIZE)
    h, w = bgr.shape[:2]
    scale = size / max(w, h)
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


def detect_faces(bgr, size: int | None = None) -> list[Face]:
    """检测人脸 —— YuNet 优先, 不可用时退回 Haar。

    `size` = 送检的缩略图长边 (默认 `YUNET_INPUT_SIZE` = 320)。
    """
    cv2 = _cv2()
    try:
        faces = _detect_faces_yunet(cv2, bgr, size)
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

    ⚠️ **兜底改成「最不坏」** (2026-12-05): 以前是「全被踢光就退回全部」
    —— 那会**输出带字幕的海报**, 而「无字幕」是用户的硬需求。现在退回
    **字幕分最低的一批** (最低分 + `SUBTITLE_FALLBACK_MARGIN` 以内),
    并给它们打上 `subtitle_suspect` 标记 → 界面上标注「可能含字幕」。

    ⚠️ 实测 (真实剧集): 「排除字幕」会把候选池从 41/44/25 帧砍到 8/8/8 ——
    兜底很常用, 所以标注很重要。
    """
    kept = [f for f in frames if f.subtitle <= limit]
    if kept:
        return kept
    if not frames:
        return []
    best = min(f.subtitle for f in frames)
    fallback = [f for f in frames
                if f.subtitle <= best + SUBTITLE_FALLBACK_MARGIN]
    for f in fallback:
        f.subtitle_suspect = True
    return fallback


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
    """画面里的人**全都**闭着眼吗 (2026-12-05 起**不再使用**)。

    ⚠️ **2026-12-05 改判主体脸**: 这条规则是 `all(...)` → 「主角闭眼 + 路人
    睁眼」的帧会被**放行**。现在改判**主体那张脸** (`subject_eyes_closed`)。
    函数保留 (外部可能还在用), 但流水线里已经不用了。
    """
    if not faces:
        return False
    return all(face_eyes_closed(cv2, bgr, f) for f in faces)


def subject_eyes_closed(cv2, bgr, face: Face) -> bool:
    """**主体这张脸**是不是闭着眼 (两只都闭) —— 2026-12-05。

    ⚠️ **从「画面里所有人脸都闭」改成「主体那张脸闭」**:
    主体已经是 `max(faces, key=area)` (面积最大的那张脸) —— 闭着眼的
    **主角**不该出现在海报上, 旁边有路人睁着眼不算理由。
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


def measure_eye_openness(cv2, bgr, face: Face) -> float | None:
    """主体两只眼睛里**更闭的那只**的睁度 (0~1)。判不出来 → `None`。

    取 min 是因为「两只都闭才算闭」这条规则 ⟺ `min < 阈值`。
    """
    r = face.right_eye
    l = face.left_eye
    if r is None or l is None:
        return None
    ro = eye_openness(cv2, bgr, face, r)
    lo = eye_openness(cv2, bgr, face, l)
    if ro is None or lo is None:
        return None
    return min(ro, lo)


def apply_eye_normalization(frames: list[FrameScore],
                            tracks: list[Track]) -> None:
    """按「此人自己的睁度 90 分位」归一化, 就地写 `frames[i].eyes_closed`。

    判定: `睁度 < min(EYE_CLOSED_THRESHOLD, EYE_RELATIVE_RATIO × 该人 p90)`

    ⚠️ **为什么要归一化**: 天生小眼睛/半闭眼的人, 绝对睁度可能只有 0.02
    → 固定阈值 0.04 会天天误拒他们。用「他自己睁得最大的那会儿」当参照
    才公平 —— **取两个门槛的较小值**: 小眼睛的人门槛更低 (不会被误拒),
    眼睛大的人门槛更严 (比通用下限还严)。

    ⚠️ **样本 < 10 帧的轨迹只绝对阈值** —— p90 在几个样本上不可靠。
    """
    import numpy as np  # noqa: PLC0415 (惰性: 没装 OpenCV 也能 import 本模块)

    owner: dict[int, int] = {}
    for t in tracks:
        for idx in t.frames:
            owner[idx] = t.track_id

    per_track: dict[int, list[float]] = {}
    for fs in frames:
        if fs.eye_openness is None:
            continue
        tid = owner.get(fs.index)
        if tid is not None:
            per_track.setdefault(tid, []).append(fs.eye_openness)

    refs: dict[int, float] = {}
    for tid, vals in per_track.items():
        if len(vals) >= 10:
            refs[tid] = float(np.percentile(np.array(vals), 90))

    for fs in frames:
        if fs.eye_openness is None:
            fs.eyes_closed = False
            continue
        limit = EYE_CLOSED_THRESHOLD
        ref = refs.get(owner.get(fs.index, -1))
        if ref is not None:
            # ⚠️ **取两者的较小值** —— 「闭眼」= 低于通用下限 **且** 明显
            #    比这个人自己的常态更闭:
            #    · 天生小眼睛的人 (p90 只有 0.03) → 门槛 0.0105 → 不会被
            #      天天误拒 (这正是要解决的事)
            #    · 眼睛大的人 (p90 0.09) → 门槛 0.0315 → 比通用下限更严
            limit = min(limit, EYE_RELATIVE_RATIO * ref)
        fs.eyes_closed = fs.eye_openness < limit


def exclude_closed_eye_frames(frames: list[FrameScore]
                              ) -> list[FrameScore]:
    """踢掉「所有人脸都闭着眼」的帧 (2026-12-05)。

    ⚠️ **全被踢光就退回全部** —— 绝不能因为「整段视频都是闭着眼」就一颗
    都不剩 (那会弹出「没有找到合适的人物画面」)。
    """
    kept = [f for f in frames if not f.eyes_closed]
    return kept if kept else list(frames)


def frame_metrics(cv2, bgr, faces: list[Face], rect: ContentRect | None = None
                  ) -> tuple[float, float, float, float, float]:
    """一帧的质量指标 —— **在 `METRIC_WIDTH` 宽的缩略图上算** (2026-12-05)。

    返回 (laplacian 方差, 灰度均值, 灰度标准差, 背景边缘密度, 字幕分)。

    「背景边缘密度」= 主体框**以外**的区域的 Canny 边缘密度 —— 这就是
    「背景不杂乱」的量化。

    ⚠️ 主体框 (`faces`) 是**原图坐标**, 这里要按缩放比例换算到缩略图
    坐标系 —— 否则框会盖错地方, 背景边缘密度就成了「整幅图的边缘密度」。

    「字幕分」也在**这张缩略图**上算 —— 不额外缩放一遍 (缩放 4K → 960
    要 2~3 ms, 白做一遍就白花 2~3 ms)。

    ⚠️ **`rect` = 有效画面区域 (2026-12-05, Phase 3)**: 有黑边时,
    **所有指标都按「有效画面」算** —— 黑边里没有边缘 (密度被稀释)、
    又是纯黑 (亮度被拉低) → 不裁掉的话四个判据全偏。
    """
    h, w = bgr.shape[:2]
    sub = bgr
    if rect is not None and rect.valid:
        sub = bgr[rect.y:rect.y + rect.h, rect.x:rect.x + rect.w]
        # 主体框挪到 sub 的坐标系
        faces = [Face(f.x - rect.x, f.y - rect.y, f.w, f.h, f.score,
                      f.landmarks) for f in faces]
        h, w = sub.shape[:2]
    img = _metric_thumbnail(sub)
    sx = 1.0                      # 原图 → 缩略图 的横坐标缩放比
    if w > METRIC_WIDTH:
        sx = METRIC_WIDTH / float(w)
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
                        span_seconds: float | None = None,
                        meta: VideoMeta | None = None):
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
        '-vf', _sample_filters(sample_fps, meta),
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


def iter_window_frames(video_path: str, center_seconds: float,
                        span: float = FINE_SPAN_SECONDS,
                        fps: float = FINE_FPS,
                        meta: VideoMeta | None = None):
    """抽 `center ± span` 的窗口, **原始分辨率**, 逐帧 yield (时间戳, 帧)。

    ⚠️ **必须原分辨率** —— 实测: 睁度判据在 960 宽缩略图上与原图
    **不一致 2/9** (有一帧原图 0.0198「闭」在 960 上读成 0.1587「睁」)。
    缩略图够不够看清字幕跟脸, 但**不够看清眼睛**。

    ⚠️ 时间戳是**绝对**的 —— `-ss` 作为输入选项时 ffmpeg 会把输出时间轴
    重置到 0, 所以第 k 帧的真实时刻 = `ss + k / fps`。
    """
    import cv2
    import numpy as np

    from video_core import no_window_kwargs  # noqa: PLC0415 (惰性: 免得循环导入)

    start = max(0.0, center_seconds - span)
    cmd = [ffmpeg_path(), '-v', 'quiet',
           '-ss', f'{start:.3f}', '-t', f'{2 * span:.3f}',
           '-i', video_path,
           '-vf', _sample_filters(fps, meta),
           '-f', 'image2pipe', '-vcodec', 'mjpeg', '-']
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL,
                            **no_window_kwargs())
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
            while True:
                j = buf.find(b'\xff\xd9')
                if j < 0:
                    break
                frame = bytes(buf[:j + 2])
                del buf[:j + 2]
                img = cv2.imdecode(np.frombuffer(frame, np.uint8),
                                   cv2.IMREAD_COLOR)
                if img is not None:
                    yield start + index / fps, img
                    index += 1
            if len(buf) > _MAX_FRAME_BYTES:
                raise RuntimeError('ffmpeg 采样流异常 (超过 32MB 仍找不到帧尾)')
    finally:
        try:
            proc.stdout.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def _encode_jpeg(img) -> bytes | None:
    """把一帧编成 JPEG 字节 (给海报用)。"""
    if img is None:
        return None
    import cv2
    ok, buf = cv2.imencode(
        '.jpg', img, [int(cv2.IMWRITE_JPEG_QUALITY), FINE_JPEG_QUALITY])
    return bytes(buf) if ok else None


def _probe_frame_size(video_path: str) -> tuple[int, int]:
    """用 ffprobe 读画面宽高 —— 读不到就返回 (0, 0)。

    ⚠️ **必须走 `get_ffprobe_path()`** (2026-12-06): 打包版 Windows 上
    ffprobe 在 `sys._MEIPASS/ffprobe/ffprobe.exe`, **PATH 上没有** ——
    写死 `'ffprobe'` 的话打包版永远读不到 → 黑边检不出 → 亮度/边缘密度/
    景别/构图中心**四个判据全偏**。
    """
    from video_core import get_ffprobe_path, no_window_kwargs  # noqa: PLC0415
    try:
        probe = subprocess.run(
            [get_ffprobe_path(), '-v', 'quiet', '-print_format', 'json',
             '-show_streams', video_path], capture_output=True, timeout=30,
            **no_window_kwargs())
        streams = json.loads(probe.stdout)['streams']
    except Exception:                                   # noqa: BLE001
        return (0, 0)
    for st in streams:
        if st.get('codec_type') != 'video':
            continue
        try:
            return (int(st.get('width') or 0), int(st.get('height') or 0))
        except (TypeError, ValueError):
            return (0, 0)
    return (0, 0)


def detect_content_rect(video_path: str,
                        frame_size: tuple[int, int] | None = None
                        ) -> ContentRect | None:
    """量出**有效画面**区域 (去掉黑边) —— 2026-12-05 (Phase 3)。

    用 ffmpeg 的 `cropdetect` 滤镜: 它扫前 N 帧, 找出比周围暗很多的
    横/竖条带。

    实测:
    - 带黑边的电影源 → `crop=1920:800:0:140` (上下各 140 像素, 占 26%)
    - 普通 16:9 → `1920:1072:0:4` (4 像素, 可忽略)
    - 竖屏 9:16 → `1072:1920:4:0` (左右各 4 像素)

    ⚠️ **宁可漏判也不要误判** —— 检出来的区域小于画面的 40% 就当「没有
    黑边」(暗场景容易被 cropdetect 误判成一大片黑)。

    **`frame_size`** = (宽, 高) —— 已知的话传进来, 省掉一次 ffprobe
    (调用方 `analyze_video` 刚探测过规格)。

    成本: 实测 0.27 秒 / 300 帧 (1080p) → 每个视频多花约 0.2 秒。
    """
    cmd = [ffmpeg_path(), '-v', 'info', '-i', video_path,
           '-vf', BLACKBAR_DETECT, '-frames:v', str(BLACKBAR_PROBE_FRAMES),
           '-f', 'null', '-']
    # ⚠️ **Windows 上别弹控制台窗口** (跟别的 ffmpeg 调用一个规矩)
    from video_core import no_window_kwargs  # noqa: PLC0415 (惰性: 免得循环导入)
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=120,
                              **no_window_kwargs())
    except (subprocess.TimeoutExpired, OSError):
        return None
    text = proc.stderr.decode('utf-8', 'replace')
    # 取**最后一个** crop= (前面的探测还在收敛)
    rect = None
    for line in text.splitlines():
        i = line.rfind('crop=')
        if i < 0:
            continue
        parts = line[i + 5:].split(':')
        if len(parts) != 4:
            continue
        try:
            cw, ch, cx, cy = (int(p) for p in parts)
        except ValueError:
            continue
        rect = (cx, cy, cw, ch)
    if rect is None:
        return None
    cx, cy, cw, ch = rect
    # 画面尺寸 (用来做合理性检查)
    if frame_size and frame_size[0] > 0 and frame_size[1] > 0:
        vw, vh = int(frame_size[0]), int(frame_size[1])
    else:
        vw, vh = _probe_frame_size(video_path)
    if vw <= 0 or vh <= 0:
        return None
    if cw < vw * BLACKBAR_MIN_RATIO or ch < vh * BLACKBAR_MIN_RATIO:
        return None                # 太小 → 当作没有黑边
    if cw >= vw and ch >= vh:
        return None                # 整幅 → 没有黑边
    # ⚠️ **只裁掉一点点的不算** (2026-12-05) —— 普通素材 cropdetect 也会
    #    报 4 像素的边 (实测 16:9 → 1920:1072:0:4), 裁掉它没有意义,
    #    反而让每个视频都白跑一遍指标。
    if (vw - cw) < vw * 0.01 and (vh - ch) < vh * 0.01:
        return None
    return ContentRect(x=cx, y=cy, w=cw, h=ch)


def _metric_thumbnail(frame):
    """质量指标用的缩略图 (宽 `METRIC_WIDTH`)。"""
    h, w = frame.shape[:2]
    if w <= METRIC_WIDTH:
        return frame
    import cv2
    return cv2.resize(frame, (METRIC_WIDTH, max(1, int(round(h * METRIC_WIDTH / w)))))


def analyse_frame(cv2, frame, index: int, timestamp: float,
                  frame_w: int, frame_h: int, portrait: bool,
                  duration_norm: float = 0.0,
                  detect_size: int | None = None,
                  rect: ContentRect | None = None,
                  scene_corr: float = 1.0,
                  cascade: bool = True):
    """把一帧算成一个 `FrameScore` (检测 + 质量指标 + 睁度 + 打分)。

    ⚠️ **粗筛和精筛共用这一个函数** (2026-12-06 统一) —— 以前粗筛在
    `analyze_video` 里**另抄了一份**, 两边会各自漂移 (实测漂了 4 处:
    级联重检 / 无脸时的字幕分 / 黑边 rect / 转场相关性)。现在只有这一份,
    粗筛调它时传 `cascade=False` (级联重检是精筛的事) 和 `scene_corr`。

    **`scene_corr`** = 与上一帧的相关性 (粗筛用来分组镜头 + 扣转场分;
    精筛不看这个 —— 那边用邻域稳定性)。

    **`cascade`** (2026-12-05): 脸太小 (小于画面高的 `FINE_MIN_FACE_RATIO`)
    或压根没检到 → 用更大的尺寸 (`FINE_DETECT_SIZE` = 640) 重检一次。
    实测 320 → 640 只多救回 **4%** 的帧, 所以只给「可疑」的帧升级。
    """
    faces = detect_faces(frame, detect_size)
    if faces and cascade and detect_size is None:
        biggest = max(faces, key=lambda f: f.area)
        if biggest.h < frame_h * FINE_MIN_FACE_RATIO:
            faces = detect_faces(frame, FINE_DETECT_SIZE) or faces
    fs = FrameScore(index=index, timestamp=timestamp, faces=faces,
                    frame_w=frame_w, scene_corr=scene_corr)
    if not faces:
        # ⚠️ **字幕分跟有没有脸无关** → 照样算 (2026-12-05)。否则一张
        #    没检到脸的帧会被当成「干净」, 兜底逻辑就判错了。
        _sub_img = frame
        if rect is not None and rect.valid:
            _sub_img = frame[rect.y:rect.y + rect.h, rect.x:rect.x + rect.w]
        fs.subtitle = subtitle_score(cv2, _metric_thumbnail(_sub_img))
        return fs
    sharp, bright, contrast, clutter, sub = frame_metrics(cv2, frame, faces,
                                                          rect)
    fs.sharpness = sharp
    fs.brightness = bright
    fs.contrast = contrast
    fs.clutter = clutter
    fs.subtitle = sub
    fs.subject = max(faces, key=lambda f: f.area)
    # ⚠️ **睁度要在原图上量** (检测是在缩略图上跑的, 缩略图里的眼睛只有
    # 几个像素, 量不出来)
    fs.eye_openness = measure_eye_openness(cv2, frame, fs.subject)
    fs.score = frame_score(fs, frame_w, frame_h, portrait=portrait,
                           duration_norm=duration_norm, rect=rect)
    return fs


def _pick_best_in_window(frames: list, exclude_subtitles: bool,
                          exclude_closed_eyes: bool,
                          frame_w: int, frame_h: int, portrait: bool,
                          duration_norm: float,
                          rect: ContentRect | None = None):
    """从邻域的若干帧里挑出**最好的一帧** (精筛阶段的核心)。

    ⚠️ **排除在这一层做**, 而不是粗筛那一层 —— 粗筛只有 1 帧/秒,
    排除掉带字幕的帧之后候选池就没剩几个了 (实测 41/44/25 → 8/8/8)。
    在**加密采样**的邻域里排除, 才是有效的 (无字幕的帧多 6~16 倍)。

    ⚠️ 兜底是「**最不坏**」: 全都不合格时, 保留字幕分最低的那批,
    并打上 `subtitle_suspect` 标记 (界面标注「可能含字幕」)。

    ⚠️ **邻域稳定性** (2026-12-06): 算每一帧跟**前后邻帧**的相关性 ——
    「跟前后**都**不像」的帧是**溶帧/叠影** (镜头切换时只跟一个邻帧不同,
    不算) → 扣分。
    """
    cv2 = _cv2()
    if not frames:
        return None, None
    scored = [(analyse_frame(cv2, img, i, ts, frame_w, frame_h, portrait,
                             duration_norm, rect=rect), img)
              for i, (ts, img) in enumerate(frames)]

    _apply_neighbourhood_stability(cv2, scored)

    # ⚠️ **排除走那两个公共函数** (2026-12-06) —— 以前这里**内联复制**
    #    了一份, 公共函数 `exclude_subtitle_frames` / `exclude_closed_eye_frames`
    #    反而**一次都没被流水线调用** → 断言脚本测的是没接线的那份。
    #    现在只有一份实现, 断言脚本测的就是真正在跑的。
    _img_of = {id(fs): img for fs, img in scored}
    only = [fs for fs, _img in scored]
    if exclude_subtitles:
        only = exclude_subtitle_frames(only)
    if exclude_closed_eyes:
        only = exclude_closed_eye_frames(only)
    pool = [(fs, _img_of[id(fs)]) for fs in only]
    if not pool:
        return None, None
    return max(pool, key=lambda p: p[0].score)


def _apply_neighbourhood_stability(cv2, scored: list) -> None:
    """邻域稳定性: 「跟前后**都**不像」的帧是溶帧/叠影 → 扣分 (2026-12-06)。

    就地改 `fs.score`。

    ⚠️ **为什么取两个差异的 min**: 镜头切换时, 新镜头的第一帧只跟**一个**
    邻帧不同 (另一个还在同镜头) → min 小 → **不算**叠影 ✓;
    溶帧/叠影是**两边都不像** → min 大 → 才扣分 ✓。
    """
    if len(scored) < 3:
        return
    smalls = []
    for _fs, img in scored:
        try:
            smalls.append(cv2.resize(
                cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (160, 90)))
        except Exception:                               # noqa: BLE001
            smalls.append(None)
    n = len(scored)
    for i, (fs, _img) in enumerate(scored):
        # ⚠️ **必须两个邻帧都有** —— 「跟前后**都**不像」需要两个证据。
        #    窗口两端只有一个邻帧 → 数据不够, 不判 (否则窗口的边界帧
        #    会莫名被扣分)。
        if i == 0 or i >= n - 1:
            continue
        diffs = []
        if smalls[i] is not None and smalls[i - 1] is not None:
            diffs.append(1.0 - histogram_correlation(smalls[i - 1], smalls[i]))
        if smalls[i] is not None and smalls[i + 1] is not None:
            diffs.append(1.0 - histogram_correlation(smalls[i], smalls[i + 1]))
        if len(diffs) < 2:
            continue
        worst = min(diffs)
        if worst <= FINE_UNSTABLE_THRESHOLD:
            continue
        unstable = (worst - FINE_UNSTABLE_THRESHOLD) / (
            1.0 - FINE_UNSTABLE_THRESHOLD)
        fs.score = max(0.0, fs.score - FINE_UNSTABLE_PENALTY * unstable)


def analyze_video(video_path: str, sample_fps: float = 2.0,
                 max_candidates: int = 50,
                 duration_seconds: float | None = None,
                 window: float = SAMPLE_WINDOW,
                 cancel_event=None,
                 exclude_subtitles: bool = False,
                 exclude_closed_eyes: bool = False,
                 fine: bool = True,
                 stage_cb=None,
                 crop_blackbars: bool = False
                 ) -> tuple[list[FrameScore], list[Track], int, int]:
    """分析一个视频 → (候选帧, 轨迹, 画面宽, 画面高)。

    **阶段1 (粗筛)**: 全采样帧跑检测 + 质量指标 + 场景检测。

    **阶段2 (跟踪)**: 用**所有**有脸的帧建轨迹, 统计「谁出现最久」。

    **阶段3 (打分 + 镜头分组)**: 加上「出现时长」的加成后重算最终分,
    并把整条采样序列按转场切成若干镜头 (一个镜头只留一帧)。

    **阶段4 (精筛, 2026-12-05 Phase 2)**: 取分数最高的 `FINE_CANDIDATES`
    个候选, 各自在 ±1 秒的邻域里按 8 fps **原分辨率**重采样, 重跑判据,
    取最好的一帧 —— **排除字幕/闭眼在这一层做** (粗筛 1 fps 排除会把
    候选池砍光, 而 8 fps 邻域里干净帧多 6~16 倍)。

    **阶段5 (选片)**: 去重 + 取 top `max_candidates` 帧 (在 GUI 里
    `select_best` 做)。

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
    从候选池里踢掉 (海报上有字幕很难看)。**全被踢光就退回「最不坏」的
    那批** —— 绝不能因为「每帧都有字幕」就一颗都不剩。
    扣分那一步 (`frame_score` 里的 `SUBTITLE_PENALTY`) **一直都在**,
    这个开关只是额外把「明显有字幕」的先踢掉。

    **`exclude_closed_eyes`** (2026-12-05): True = 把「画面里的人**全都**
    闭着眼」的帧踢掉 (闭着眼的画面当海报像睡着了)。同样有兜底: 全被踢光
    就退回全部。判不出来的情况 (侧脸 / 脸太小) **不拒**。

    ⚠️ 这两个排除**只在精筛阶段做** (2026-12-05 Phase 2) —— 粗筛只有
    1 帧/秒, 在那一层排除会把候选池砍到 8/8/8 (实测), 而「字幕是间歇
    出现的」→ 加密采样才看得见干净的间隙。排除发生在**轨迹和时长加成
    之后** → 「谁出现得最久」的统计不受影响。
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

    # ⚠️ **源素材规格** (2026-12-05, Phase 3) —— 隔行要 yadif、非方形像素
    #    要拉宽、HDR 要调色。实测的 9 段素材都是普通的 progressive/bt709,
    #    所以这些分支平时**一个都不走**。
    _meta = probe_video_meta(video_path)

    # ⚠️ **黑边 (有效画面区域) —— 每个视频量一次** (2026-12-05, Phase 3)。
    #    实测: 带黑边的电影源 → 上下各 140 像素 (占画面高 26%)。
    #    不裁掉的话 **亮度/对比度/边缘密度/景别/构图中心** 五个判据全偏。
    _rect = detect_content_rect(video_path,
                                frame_size=(_meta.width, _meta.height))

    frames_iter = iter_sampled_frames(video_path, sample_fps, start, span,
                                      meta=_meta)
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

            # ⚠️ **粗筛也走 `analyse_frame`** (2026-12-06) —— 以前粗筛在
            #    这里**另抄了一份**判据计算, 两边各自漂移 (实测漂了 4 处:
            #    级联重检 / 无脸时的字幕分 / 黑边 rect / 转场相关性)。
            #    现在只有 `analyse_frame` 一份; 粗筛只关掉「级联重检」
            #    (那是精筛的事 —— 粗筛要的是快)。
            fs = analyse_frame(cv2, frame, index, ts, frame_w, frame_h,
                               portrait, duration_norm=0.0,
                               rect=_rect, scene_corr=corr, cascade=False)
            scored.append(fs)
            if fs.subject is not None:
                raw_by_index[index] = (fs.subject.x, fs.subject.y,
                                       fs.subject.w, fs.subject.h)
    finally:
        # 取消/异常 → 显式关掉生成器 → 管道关闭, ffmpeg 收到 EPIPE 走人
        frames_iter.close()

    # ⚠️ **镜头分组要在「全部采样帧」上做** (2026-12-05) —— 不是在候选池上。
    #    候选是稀疏的 (散布在时间轴上), 中间那些「切换点」根本不在池子里 →
    #    整段被算成 1 个镜头 → 「一个镜头最多一张」把候选压到只剩 1 张。
    build_shots(scored)

    # ⚠️ **不再淘汰转场帧** (2026-12-05): 原来 `is_scene_cut` 把「每个镜头的
    #    第一帧」直接丢掉 —— 1 fps 抽样时那恰恰是好画面。转场现在只**扣分**
    #    (`TRANSITION_PENALTY`)。
    usable = [s for s in scored if s.subject is not None]

    # 轨迹建在**全部**有脸的帧上 (不是只有 top 50) —— 「出现最久」才是真的
    tracks = build_tracks(usable, frame_w, raw_by_index, sample_fps)

    # 时长加成 → 按**最终分**取 top N 候选
    norms = duration_norm(usable, tracks)
    for s in usable:
        s.score = frame_score(s, frame_w, frame_h, portrait=portrait,
                              duration_norm=norms.get(s.index, 0.0),
                              rect=_rect)

    # ⚠️ **闭眼的判定要等轨迹建好** (2026-12-05): 要用「此人自己的睁度
    #    90 分位」做归一化, 否则天生小眼睛的人会被天天误拒。
    apply_eye_normalization(usable, tracks)

    # ⚠️ **排除不在粗筛这一层做** (2026-12-05, Phase 2) —— 粗筛只有
    #    1 帧/秒, 在这里排除会把候选池砍光 (实测 41/44/25 → 8/8/8),
    #    而**字幕是间歇出现的**, 1 fps 看不见那些「干净的间隙」。
    #    排除挪到**精筛** (邻域 8 fps) 那一层做 → 无字幕的帧多 6~16 倍。
    #    扣分那一步 (`frame_score` 里的 SUBTITLE_PENALTY) 一直都在。
    pool = diversify_by_shot(usable)
    coarse = sorted(pool, key=lambda s: s.score, reverse=True)

    if not fine:
        candidates = coarse[:max_candidates]
        candidates.sort(key=lambda s: s.index)
        return candidates, tracks, frame_w, frame_h

    # ---- 精筛 (2026-12-05): 候选邻域加密重采样 ----
    if stage_cb is not None:
        try:
            stage_cb('精筛')
        except Exception:                              # noqa: BLE001
            pass
    refined: list[FrameScore] = []
    for c in coarse[:FINE_CANDIDATES]:
        if cancel_event is not None and cancel_event.is_set():
            raise AnalysisCancelled()
        _norm = norms.get(c.index, 0.0)
        _win = list(iter_window_frames(video_path, c.timestamp, meta=_meta))
        best, best_img = _pick_best_in_window(_win, exclude_subtitles,
                                              exclude_closed_eyes,
                                              frame_w, frame_h, portrait,
                                              _norm, rect=_rect)
        if best is None:
            continue
        # ⚠️ **索引沿用粗筛候选的** —— 精筛帧在窗口里的位置跟全局采样
        #    序号对不上, 而 `duration_norm` / 轨迹归属都靠这个索引。
        best.index = c.index
        best.shot_id = c.shot_id
        best.duration_norm = _norm
        # ⚠️ **把选中的那一帧存成 JPEG** —— 出图时**直接写盘**, 不用再按
        #    时间戳 re-seek 抽一遍 (那样抽出来的可能不是被评分的那一帧)。
        if crop_blackbars and _rect is not None and _rect.valid:
            # ⚠️ **出图裁掉黑边** (2026-12-05, 界面开关, **默认关**) ——
            #    裁了画面比例会变 (16:9 的电影源 → 2.4:1), 有人喜欢
            #    保留黑边, 有人不要 → 交给用户选。
            best_img = best_img[_rect.y:_rect.y + _rect.h,
                               _rect.x:_rect.x + _rect.w]
        best.jpeg = _encode_jpeg(best_img)
        refined.append(best)

    candidates = sorted(refined, key=lambda s: s.score, reverse=True)
    candidates = candidates[:max_candidates]
    candidates.sort(key=lambda s: s.timestamp)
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
    """海报文件名: `{视频名}_p1.jpg`

    ⚠️ **名字要洗过** (2026-12-05): 标题来自 ffprobe 的元数据, 是自由
    文本 —— `AC/DC` 会让输出路径多出一层目录 (写不进去), `12:34` 在
    Windows 上根本非法。洗完的名字跟「查看已有截图」那边对齐。

    ⚠️ **扩展名是 `.jpg`** (2026-12-05 用户要求): 海报最终出图用 JPEG,
    不是 PNG —— 同样的画面 PNG 大好几倍, 而海报是给人看/给人用的。

    ⚠️ **`_best` → `_p`** (2026-12-05): 它是「第 N 张」, 不是「最佳」——
    叫 `_best` 容易让人以为每张都是最优的那张。
    """
    from video_core import safe_base_name  # noqa: PLC0415 (惰性: 免得循环导入)
    return f'{safe_base_name(base_name)}_p{index}.jpg'


def poster_dest_for(parent: str) -> str:
    """海报地址 = 父目录 + 固定子目录 poster。

    **只在 win32** 转反斜杠 —— 和 `snapshot_dest_for` 同一个规矩
    (截图地址是 win32 才转, 迁移地址是无条件转; 这里跟截图地址走)。
    """
    path = os.path.join(parent, 'poster')
    return path.replace('/', '\\') if sys.platform == 'win32' else path
