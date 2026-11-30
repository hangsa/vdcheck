# PersonFromVid 调研 —— 能否集成进 vdcheck（2026-11-30）

调研对象：[codeprimate/personfromvid](https://github.com/codeprimate/personfromvid) v1.4.1
（**完整源码已下载到本地核对**，不只是看 README）

---

## 1. 它是干什么的

**从视频里挑出「构图好、有人物」的帧，并按姿态/景别/头部朝向分类** —— 目标是给
LoRA 训练、人脸数据集做素材。

| 能力 | 实现 |
|---|---|
| 人脸检测 | `yolov8s-face`（Ultralytics，PyTorch）或 SCRFD（ONNX） |
| 姿态估计 | `yolov8s-pose`（Ultralytics） |
| 头部朝向 | `sixdrepnet`（safetensors） |
| 人脸修复 | `GFPGANv1.4`（可选，`--face-restoration`） |
| 姿态分类 | 站 / 坐 / 蹲 |
| 景别分类 | 特写 / 中景 / 全身 |
| 帧选择 | 关键帧（I 帧）优先 + 时间采样（默认每 0.25s 一帧）+ 感知哈希去重 |
| 质量过滤 | 模糊度 / 亮度 / 对比度 |

输出：JPG/PNG + JSON 元数据。

---

## 2. 在你的机器上能不能顺畅跑？—— **能，而且必须用 GPU**

你的配置：**RTX 3060 12GB** + **i5-12490F**（10 核 16 线程）+ **32GB 内存**

### 2.1 它自带 GPU 加速，用的是 PyTorch CUDA

设备选择逻辑（`personfromvid/models/*_estimator.py` 的 `_resolve_device`）：

```python
if device == "auto":
    if torch.cuda.is_available():
        return "cuda"
    return "cpu"
```

默认 `device=auto` → **有 CUDA 就自动用 GPU**。

### 2.2 模型很小，3060 12GB 绰绰有余

| 模型 | 大小 | 格式 |
|---|---|---|
| `yolov8s-face` | 22 MB | PyTorch |
| `yolov8s-pose` | 22 MB | PyTorch |
| `sixdrepnet` | 7 MB | safetensors |
| `GFPGANv1.4`（可选） | 348 MB | PyTorch |

**全部模型加起来 < 400 MB**（不含 GFPGAN 只有 ~50MB）。
推理时的显存占用远小于 12GB —— `yolov8s` 是 nano/small 级别的模型，
输入 640×640，batch size 默认 8 → **显存占用大概几百 MB**。

→ **RTX 3060 12GB 跑它非常轻松**，显存完全不是瓶颈。

### 2.3 但它有两个「慢」的地方，都**不在 GPU 上**

这是关键 —— 它的 GPU 加速**只覆盖模型推理**，别的地方是纯 CPU：

| 环节 | 实现 | 在哪跑 |
|---|---|---|
| 找 I 帧 | `ffprobe -show_frames -show_entries frame=pkt_pts_time,pict_type` | **CPU**（且要**逐帧**解析整个视频的 JSON！） |
| 抽帧 | `cv2.VideoCapture` + `cap.set(CAP_PROP_POS_MSEC, ...)` + `cap.read()` | **CPU**（OpenCV 的软件解码，**没有**用 ffmpeg 的 `-hwaccel`） |
| 模型推理 | torch / onnxruntime | **GPU** |
| 存 PNG | `cv2.imwrite` | CPU |

⚠️ **抽帧用 OpenCV 的 `VideoCapture`** —— 而我们刚好在 vdcheck 里实测过：
**OpenCV 的 seek 是「跳到关键帧再解」，硬件解码器做不到这个**。

### 2.4 性能估算（按 1 小时 1080p 视频）

`ffprobe -show_frames` 要**列出视频的每一帧**（25fps × 3600s = 9 万帧），
解析成 JSON —— 这一步对 CPU 就不友好。

| 阶段 | CPU / GPU | 1 小时视频的量级估计 |
|---|---|---|
| ffprobe 逐帧分析 | CPU | 几秒~十几秒 |
| 抽帧（0.25s 采样 → 14400 帧候选） | CPU（OpenCV 解码） | **几十秒~几分钟**（解码是主开销） |
| 人脸+姿态+头部推理（14400 帧） | **GPU** | 3060 上约 **几十秒~几分钟** |
| GFPGAN 人脸修复 | GPU | 明显更慢（348MB 模型 + GAN） |

**结论**：**能跑，但 GPU 只帮上了推理那一段**（可能占总时间 30~50%）。
抽帧那段是 CPU 瓶颈。

### 2.5 对比 vdcheck 现在的处境

有意思的是 —— **vdcheck 的「定点截图」和 PersonFromVid 的抽帧是同一个瓶颈**，
而且我们**已经解决了一半**：

- vdcheck 用 **ffmpeg** 抽帧，能精确控制 `-ss` 的位置（输入 seek / 输出 seek）
- PersonFromVid 用 **OpenCV `VideoCapture`**，seek 精度和性能都不如 ffmpeg

---

## 3. 能不能集成进 vdcheck？—— **能，但有三个真实的障碍**

### 障碍 1：依赖爆炸（**最大的问题**）

PersonFromVid 的依赖：

```
torch>=2.0  torchvision  ultralytics  gfpgan  onnxruntime
opencv-python  ffmpeg-python  Pillow  numpy  safetensors
click  rich  pydantic  PyYAML  requests  tqdm  platformdirs
```

vdcheck 现在**只有一个第三方依赖：PySide6**。

这是 CLAUDE.md 里明确写过的原则：

> Rationale: The project has exactly one third-party dep (PySide6); adding openpyxl/xlrd
> would touch `build.bat`'s `pip install` and the PyInstaller bundle, and the packaged exe
> can only be verified on Windows.

加上 torch 之后：
- **安装包从 ~80MB 变成 ~2.5GB**（torch+CUDA runtime 占大头）
- `build.bat` 的 `pip install PySide6 pyinstaller` 要加 torch/torchvision/ultralytics
- **PyInstaller 打包 torch + CUDA 是出了名的难搞**（CUDA 的 `.dll` 有一堆动态加载）
- 打包体积会从几十 MB 变成 **2GB+**

### 障碍 2：模型要**联网下载**

模型不在包里，第一次运行要 `requests.get` 从 GitHub / Ultralytics 下载到
`C:\Users\{user}\AppData\Local\codeprimate\personfromvid\Cache\`。

- 离线环境 / 内网机器 → **跑不了**
- 打包成 exe 给客户 → 客户第一次运行要联网下模型

vdcheck 现在的设计是「**ffmpeg 塞进包里，零配置**」。

### 障碍 3：功能定位不同，不是同一类工具

| | vdcheck | PersonFromVid |
|---|---|---|
| 目的 | 质检（码率/采样率）+ 按时间点截图 | 造数据集（挑好帧 + 分类） |
| 交互 | GUI | CLI + YAML 配置 |
| 输出 | 定点 PNG | 分类后的数据集 + JSON |

PersonFromVid 的输出是「**训练素材集**」，不是「给人看的截图」。

---

## 4. 三个可选方案

### 方案 A：**不做**（推荐）

vdcheck 是**质检工具**，PersonFromVid 是**造数据集工具**。
硬塞进来会：
- 把 80MB 的 exe 变成 2GB+
- 破坏「零配置」的设计
- 引入 torch / CUDA 打包这个大坑
- 换来的功能（姿态分类、头部朝向）**在质检场景里用不上**

### 方案 B：**调用外部程序**（次选，如果确实要用）

不把 PersonFromVid 塞进 vdcheck，而是：
- vdcheck 加一个「导出数据集」按钮 → **调外部的 `personfromvid` 命令**
- 用户自己 `pip install personfromvid`（或我们给个一键安装脚本）
- vdcheck 只负责**生成一份 YAML 配置**（时间点、输出目录、参数）

**优点**：vdcheck 保持轻量；缺点：用户要装两个东西。

### 方案 C：**只借它的「抽帧」思路，自己实现**（如果需求是「自动挑好帧」）

如果我们真正想要的是「**自动挑出构图好的帧**」这个能力，
我们可以**只实现检测部分**，用**更轻的方案**：

- 用 **OpenCV 的 Haar 级联**（`cv2.data.haarcascades`，**OpenCV 自带，零下载**）
  做脸/人体检测 —— 精度不如 yolov8s，但**不需要任何模型下载**
- 或者用 ONNX Runtime + 一个小的 ONNX 模型（几十 MB，可打包进 exe）

这样能加「自动挑选含人物的帧」功能，而不引入 torch。

---

## 5. 我的建议

**先问清楚需求**：「自动挑好帧」这个能力，你是要用来**做什么**？

- **做训练数据集**（LoRA / 人脸数据集）→ 用 **PersonFromVid 本体**（方案 B），
  别自己造 —— 它的姿态分类、头部朝向、GFPGAN 修复都是有价值的，
  自己实现是重复造轮子
- **想在 vdcheck 里快速看「哪个时间点有人」** → 用 **方案 C 的轻量版**
  （OpenCV 自带的 Haar 级联，零依赖零下载）

### 关于「你的机器能不能跑」的最终回答

**能，而且会很流畅**（3060 12GB 对它来说绰绰有余，显存占用几百 MB）。
真正会拖慢的是**抽帧**那段 CPU 活，而那部分**我们已经在 vdcheck 里解决过**
（并行 ffmpeg + 实测选快的那条路）。

---

## 附：关键事实速查

| 项 | 事实 | 出处 |
|---|---|---|
| 设备自动选择 | `torch.cuda.is_available()` → `cuda` | `models/*_estimator.py` 的 `_resolve_device` |
| 默认采样间隔 | 0.25 秒 | `data/config.py:113` |
| 默认 batch size | 8（上限 64） | `data/config.py:70` |
| 抽帧方式 | `cv2.VideoCapture` + `CAP_PROP_POS_MSEC` | `core/frame_extractor.py:507` |
| I 帧分析 | `ffprobe -show_frames -show_entries frame=pkt_pts_time,pict_type` | `core/frame_extractor.py:280` |
| 模型总大小 | ~50MB（不含 GFPGAN）/ ~400MB（含） | `models/model_configs.py` |
| 最低要求 | Python 3.10+ / 4GB RAM / 1GB 磁盘 | README |
| 推荐要求 | Python 3.11+ / 8GB+ RAM / **NVIDIA CUDA GPU** / 5GB+ 磁盘 | README |
| 许可 | GPL-3.0-or-later | `pyproject.toml` |
| 代码量 | ~20700 行 Python | 本地统计 |
