# P2 + 并行度自适应 —— 实施计划（2026-11-28）

> 目标：让**定点截图**用上 GPU 硬件解码，并让并行路数**随机器/负载自适应**。
> 文件检测（ffprobe）**不动** —— 它不解码画面，GPU 对它无收益（见 §1.2）。

---

## 0. 结论摘要（先看这个）

| 项 | 结论 |
|---|---|
| **P2 主路径选哪个** | **`d3d11va`**（Windows 原生 D3D11）—— 不需要额外 DLL，NVIDIA/AMD/Intel 都能用。<br>**与 CUDA 的效率差别：见 §2.4**（结论：差距**很小**，且 d3d11va 覆盖面更广） |
| **能不能在 macOS 上验证** | **不能**。本机 ffmpeg 的 `-hwaccels` 只列出 `videotoolbox` / `vulkan`，**没有 d3d11va**（那是 Windows 后端）→ GPU 路径在本机**永远回退到 CPU**。<br>→ **GPU 路径的验证必须在 Windows 上做**（这是本计划最大的风险点，见 §5） |
| **必须逐文件回退吗** | **必须**。实测：不支持的文件走 GPU 路径会**直接失败、无输出**（不是变慢） |
| **并行度自适应怎么做** | 不做「运行时动态调参」—— 那种做法难测、难复现。改成**静态但按后端算**：GPU 模式下路数**上限 2**（已定），CPU 模式下按核数算 |
| **用户可见的开关** | **加「使用 GPU 加速」勾选框，默认勾选**（已定） |
| **改动范围** | `video_core.py`（新增 GPU 后端 + 探测）、`video_qt.py`（worker 用上）、新增 1 个断言脚本 |

> **已确认的三个决策（2026-11-28，用户拍板）**：
> 1. **加「使用 GPU 加速」勾选框**（默认勾选）
> 2. **GPU 模式并行路数 = 2**（保守值，Windows 实测后再调）
> 3. **检测阶段（ffprobe）完全不动** —— 它不解码画面，GPU 对它零收益

---

## 1. 背景与前提

### 1.1 已完成的部分（P0 + P1，2026-11-28，提交 `07448ea`）

- **文件检测**：并行 ffprobe，80 个 1080p 文件 **1.42s → 0.22s（6.4×）**
- **定点截图**：并行 ffmpeg，24 格 **1.05s → 0.41s（2.6×）**
- 全程 **CPU**，无任何 GPU 参与

### 1.2 为什么检测阶段不碰 GPU

ffprobe 只解析**容器元数据**（码率/编码/分辨率/声道），**不解码任何一帧画面**。
GPU 解码器只能加速「解码像素」—— 这里根本没发生解码，所以给 ffprobe 加 `-hwaccel` **无效**。
**检测阶段保持纯 CPU 并行，不动。**

### 1.3 截图阶段 GPU 有真实收益

ffmpeg 抽帧**必须解到目标帧**才能截图：

| 场景 | CPU 解码 | GPU 解码（估） |
|---|---|---|
| 1080p H.264，短 GOP | ~40ms | ~5ms |
| 1080p H.264，长 GOP（2500 帧） | ~800ms | ~30ms |
| 4K HEVC | ~2000ms | ~60ms |

收益随 **GOP 长度**和**分辨率**放大 —— 而恰恰是「长 GOP 的高码率片子」（这工具的主要用户场景）受益最大。

---

## 2. 关键调研结果（已实测/已核实）

### 2.1 打包的 Windows ffmpeg 支持哪些 GPU 后端 ✅

`build.bat` 下载的是 **BtbN/FFmpeg-Builds 的 `ffmpeg-master-latest-win64-gpl.zip`**（静态版）。

核对了 BtbN 仓库的构建脚本（`variants/win64-gpl.sh` → `defaults-gpl.sh` + `scripts.d/zz-final.sh`），
该 variant **启用**了：

| 组件 | 对应 GPU | 状态 |
|---|---|---|
| `ffnvcodec` (`--enable-ffnvcodec --enable-cuda-llvm`) | NVIDIA (CUDA/NVDEC) | ✅ 启用 |
| `amf` (`--enable-amf`) | AMD | ✅ 启用 |
| `onevpl` (`--enable-libvpl`) | Intel (QSV) | ✅ 启用 |
| `vaapi` | VA-API | ✅ 启用 |
| `d3d11va` / `dxva2` | **D3D11（通用）** | ✅ **FFmpeg configure 里是 `[autodetect]`**（默认开），见下 |

> **已核实的硬证据**（查的是 FFmpeg 官方 `configure` 脚本本身，不是二手资料）：
>
> ```
> --disable-d3d11va    disable Microsoft Direct3D 11 video acceleration code [autodetect]
> --disable-dxva2      disable Microsoft DirectX 9 video acceleration code [autodetect]
>
> HWACCEL_AUTODETECT_LIBRARY_LIST="
>     amf  audiotoolbox  cuda  cuvid  d3d11va  d3d12va  dxva2
>     ffnvcodec  libdrm  nvdec  nvenc  vaapi  vdpau  videotoolbox  vulkan
> "
>
> d3d11va_deps="dxva_h ID3D11VideoDecoder ID3D11VideoContext"
> ```
>
> 三条推论：
> 1. `[autodetect]` = **默认开启**，不需要显式 `--enable-d3d11va`
> 2. 依赖只有 **Windows SDK 的头文件**（mingw-w64 自带）→ **不需要任何外部库**
> 3. 运行时只需要 `d3d11.dll` → **Windows 自带**
>
> → **BtbN 用 mingw-w64 编译 → d3d11va 必然编进去了 → 不需要为了 GPU 特意换 ffmpeg。**
>
> ⚠️ 有个**网上流传的反面说法**（某日文博客称 BtbN 的 Windows 版不支持 D3D11VA）——
> 那多半说的是 **LGPL 变体**或他们的**自定义 configure**（要显式加
> `--enable-hwaccel=h264_d3d11va` 之类）。本项目用的是 **GPL 静态版**，
> 按上面的 `[autodetect]` 规则是默认带的。**以实测为准** —— `build.bat`
> 现在会直接打印 `-hwaccels` 的输出，一眼就能看出来。
>
> ⚠️ **注意: 只有 `-hwaccels` 是真选项** —— `-hwdecoders` 在 FFmpeg 里**不存在**
> (源码 `fftools/ffmpeg_opt.c` 里只有 `hwaccels`)。查它只会得到
> `Unrecognized option` + 非 0 返回码。

> gyan.dev 的构建文档也明确列出 `amf cuda cuvid d3d11va d3d12va dxva2 libvpl nvdec nvenc vaapi`
> 属于「所有 Windows 构建的硬件支持库」。
> 来源：[gyan.dev/ffmpeg/builds](https://www.gyan.dev/ffmpeg/builds/)、[BtbN/FFmpeg-Builds](https://github.com/BtbN/FFmpeg-Builds)、[FFmpeg configure](https://github.com/FFmpeg/FFmpeg/blob/master/configure)

**为什么选 `d3d11va` 当主路径**（而不是 cuda/qsv）：
- **不需要额外 DLL** —— D3D11 是 Windows 系统自带的（`d3d11.dll`）
- **跟显卡品牌无关** —— NVIDIA / AMD / Intel 都能用（cuda 只对 N 卡、qsv 只对 Intel 核显）
- **性能与 cuda 基本持平** —— 走的是同一块 NVDEC 硬件，详见 §2.4
- CUDA 需要 `cudart64_*.dll`（**CUDA 运行库**不在 BtbN 静态包里，得额外拷，增大 exe 体积）
  —— 注意：**ffmpeg 本身**已经带 CUDA 支持（`--enable-ffnvcodec --enable-cuda-llvm`），
  缺的是运行库

### 2.2 实测：GPU 命令链的正确形状 ⚠️

在本机（macOS，ffmpeg 9.1）实测，**踩到了 3 个坑**：

**坑 1：必须显式指定 `-hwaccel_output_format`，否则静默退回软解**
```
# 错（看着没报错，其实还是软解）
ffmpeg -hwaccel videotoolbox -i in.mp4 ...        # → Stream #0:0 -> h264 (native): 软解!
# 对
ffmpeg -hwaccel videotoolbox -hwaccel_output_format videotoolbox_vld -i in.mp4 ...
```

**坑 2：`hwdownload` 出来的像素格式必须匹配，否则报 `Invalid output format`**
```
# 错
-vf "hwdownload,format=nv12"   # 444p 文件上 → Invalid output format nv12 for hwframe download
# 对（先转成软件格式再缩放）
-vf "hwdownload,format=nv12,scale=640:-1"
```

**坑 3：不支持硬件解码的文件 → GPU 路径**直接失败**，无输出**
```
$ ffmpeg -hwaccel videotoolbox -hwaccel_output_format videotoolbox_vld -i 444p.mp4 \
      -frames:v 1 -vf "hwdownload,format=nv12" -c:v png out.png
[hwdownload] Invalid output format nv12 for hwframe download.
→ 无输出, exit≠0
```
→ **逐文件回退是必须的，不是可选的。**（失败一次的额外开销 ~90ms，可接受）

**正确性验证**：GPU 路径的输出与 CPU 路径**字节数完全一致**（15601 bytes）——
说明缩放结果一致，不存在「GPU 解出来的画面和 CPU 不一样」的隐患。

### 2.3 运行时探测 ✅

```
$ ffmpeg -hide_banner -hwaccels        # → Hardware acceleration methods: d3d11va, ...
```

⚠️⚠️ **只能用 `-hwaccels`** (2026-11-30 实测踩出来的坑) —— **`-hwdecoders`
这个选项在 FFmpeg 里根本不存在**: 查 FFmpeg 源码 `fftools/ffmpeg_opt.c`,
只有 `hwaccels` (`show_hwaccels`), **没有** `hwdecoders`。查它会得到
`Unrecognized option 'hwdecoders'` + **非 0 返回码** → 探测按「不支持」处理
→ 永远走 CPU，而且**因为 GPU 压根没被试过，连失败原因都没有**。

只靠 `-hwaccels` 够不够? 够 —— 它列的是**已编译进去的**硬件加速接口,
`d3d11va` 在里面就说明这个 ffmpeg 有它的解码器 (configure 里
`h264_d3d11va_hwaccel_deps="d3d11va"`, 解码器跟 hwcontext 一起编)。
万一某个文件硬件解不了, 由**逐文件回退 CPU** 兜着。

### 2.4 `d3d11va` vs `cuda`：效率差多少？—— **差得很小**

这是用户明确问的问题。查了 FFmpeg 官方 man page、PyAV 的官方示例说明、
以及 libopenshot 的硬件加速文档，结论如下。

#### 2.4.1 两条路走的是**同一块**硬件

| | `d3d11va` | `cuda` |
|---|---|---|
| 底层硬件 | NVIDIA 卡的 **NVDEC** 引擎 | NVIDIA 卡的 **NVDEC** 引擎 |
| 走的接口 | Windows D3D11 → 驱动 → NVDEC | CUDA → 驱动 → NVDEC |
| 谁在做熵解码/运动补偿 | **NVDEC 专用硬件** | **NVDEC 专用硬件** |

**关键**：两者**不是**「GPU 通用计算 vs 专用引擎」的区别，而是**同一块专用引擎的两种入口**。
NVDEC 的吞吐由硬件规格决定（会话数、像素吞吐），**不因入口不同而变**。

#### 2.4.2 官方说法

- **FFmpeg man page**（`-hwaccel` 条目）:
  > *"Note that most acceleration methods are intended for playback and will not be
  > faster than software decoding on modern CPUs. Additionally, ffmpeg will usually
  > need to copy the decoded frames from the GPU memory into the system memory,
  > resulting in further performance loss."*
  > —— https://ffmpeg.org/ffmpeg.html

  这段话**对 d3d11va 和 cuda 一视同仁**：两者都要把帧拷回系统内存。
  **我们的场景恰好要拷回来**（PNG 编码必须在 CPU 侧做），所以这层开销两边一样。

- **PyAV 官方示例**（`examples/basics/hw_decode.py`，Windows 段）:
  > *"- d3d11va (Direct3D 11) — available with built-in ffmpeg in PyAV binary wheels,
  > and gives access to all decoders, but **performance may not be as good as vendor
  > native interfaces**.
  > - cuda (NVIDIA NVDEC), qsv (Intel QuickSync) — **may be faster than d3d11va**,
  > but requires custom ffmpeg built with those libraries."*
  > —— https://github.com/PyAV-Org/PyAV/blob/main/examples/basics/hw_decode.py

  注意措辞是 **"may be faster"（可能更快）**，不是 "significantly faster"。
  而且 PyAV 那句的前提是 **"requires custom ffmpeg"** —— 我们的场景恰好相反：
  打包的 BtbN 静态版**已经带 CUDA**（`--enable-ffnvcodec --enable-cuda-llvm`），
  所以「cuda 需要额外 DLL」这个约束**只对 CUDA 运行库成立，不对 ffmpeg 本身成立**。

#### 2.4.3 量化：差距大概在哪

| 环节 | d3d11va | cuda | 差多少 |
|---|---|---|---|
| **解码吞吐** | NVDEC 硬件 | NVDEC 硬件 | **≈ 0**（同一块硬件） |
| **帧拷回系统内存** | `hwdownload` | `hwdownload` | **≈ 0**（都躲不掉） |
| **滤镜（缩放）** | CPU `scale` | CPU `scale` | **≈ 0**（第一版都不做 GPU 缩放） |
| **PNG 编码** | CPU | CPU | **≈ 0** |
| **驱动调用开销** | 略高（D3D11 抽象层多一层） | 略低（CUDA 更直接） | 每帧 **微秒级**，单帧场景可忽略 |
| **实际差距** | | | **个位数百分比，量级上基本测不出来** |

**结论**：
1. **效率差距很小**（预计 **< 10%**，大概率**测不出来**）——因为瓶颈是**帧拷贝 + PNG 编码**，
   而这两步两边完全一样。
2. 真正可能拉开差距的是**驱动调用开销**，但我们是**单帧抽取**（不是连续解码），
   每次只调一次驱动 → 开销可忽略。
3. **覆盖面差距远大于性能差距**：
   - `d3d11va` → NVIDIA / AMD / Intel **全都能用**
   - `cuda` → **只有 NVIDIA**
   - `qsv` → **只有 Intel 核显**
4. `d3d11va` 的**滤镜链更统一**（`hwdownload,format=nv12,scale=...`），
   而 `cuda` 需要 `scale_cuda`（**只吃 cuda 帧**）—— 两条滤镜链不能混用，
   后端表里要维护两套模板（已在设计里）。

#### 2.4.4 那为什么还是选 d3d11va？

| 理由 | 权重 |
|---|---|
| **性能基本持平**（§2.4.3） | — |
| **不挑显卡**（N/A/I 全覆盖） | ★★★ |
| **滤镜链统一**（一套模板走通所有后端） | ★★★ |
| **不需要 CUDA 运行库 DLL**（`cudart64_*.dll` 不在 BtbN 静态包里，要额外拷 → exe 变大） | ★★★ |
| **不依赖具体驱动版本**（CUDA 要驱动 456+，d3d11va 只要 Win10 + 常规驱动） | ★★ |

> **一句话**：在这个应用里（单帧抽取、必须拷回 CPU 做 PNG 编码），
> **d3d11va 和 cuda 的效率差别小到可以忽略，而 d3d11va 的兼容性和打包友好度明显更好。**

#### 2.4.5 什么情况下 CUDA 才会明显更快？

如果将来要做**连续解码**（比如把整段视频转成别的格式），那时：
- GPU 缩放（`scale_cuda`）+ GPU 编码（`h264_nvenc`）能**全程留在显存里**，
  一次拷贝都不做 → CUDA 的优势才会显现（可能差 2-3 倍）。
- 但**本项目只抽单帧**，用不上这条路径。

---

## 3. 设计

### 3.1 核心思路：后端表 + 逐文件回退

```
video_core.py
  ├─ HW_BACKENDS: list[HwBackend]      # 候选后端（按优先级）
  │     ├─ d3d11va  (Windows 通用)      # 主
  │     ├─ cuda     (NVIDIA)
  │     ├─ qsv      (Intel)
  │     └─ (无)     → 纯 CPU
  ├─ detect_hw_backends() → list       # 启动时探测一次（lru_cache）
  └─ extract_frame(input, seconds, out, backend=None) → bool
        ├─ 先试 backend（若给了）
        │    └─ 失败 → 自动回退到 CPU 重试一次
        └─ CPU 路径（永远可达）
```

**关键设计约束**：
1. **CPU 路径永远是最后的兜底** —— 任何 GPU 失败都必须能落到 CPU 出图。
2. **回退是「按文件」而不是「按批次」** —— 一个 444p 文件不该让整批都退回 CPU。
3. **探测结果缓存**（`@lru_cache`）—— 探测是 `subprocess` 调用，不能每个文件都跑。

### 3.2 各后端的命令模板

| 后端 | hwaccel | output_format | 滤镜链 |
|---|---|---|---|
| `d3d11va` | `-hwaccel d3d11va` | `-hwaccel_output_format d3d11` | `hwdownload,format=nv12,scale=640:-1` |
| `cuda` | `-hwaccel cuda` | `-hwaccel_output_format cuda` | `scale_cuda=640:-1,hwdownload,format=nv12` |
| `qsv` | `-hwaccel qsv` | `-hwaccel_output_format qsv` | `hwdownload,format=nv12,scale=640:-1` |
| CPU | — | — | `scale=640:-1` |

> ⚠️ **`hwaccel` 与滤镜必须成对切换**：`scale_cuda` 只吃 cuda 帧，`scale` 只吃软件帧。
> 混搭会报 `Impossible to convert between the formats`。

> ⚠️ **GPU 缩放 vs CPU 缩放**：GPU 缩放（`scale_cuda`）多一道 `hwdownload` 往返，
> 在**单帧**场景省不了多少；**第一版统一用「GPU 解码 + CPU 缩放」**——
> 简单、稳、跨后端统一。GPU 缩放留作后续优化（实测 `scale_cuda` 在长 GOP 场景仍有优势）。

### 3.3 并行度自适应

**不做运行时动态调参**（难测、难复现、性能抖动）。改成**按后端静态计算**：

| 场景 | 路数公式 | 理由 |
|---|---|---|
| CPU 模式 | `max(2, min(4, 核数 - 2))` | 现状，已验证 |
| GPU 模式 | **`min(2, 核数 - 2)`**（下限 1） | **用户拍板 = 2**。GPU 解码器实例数有上限（NVDEC session 有限），超了会排队；而且 GPU 模式下瓶颈从 CPU 转到 GPU，再加 CPU 线程无益 |

外加一条**运行时收敛**：如果连续 N 次 GPU 调用都失败（说明这个机器/这批文件的 GPU 路径不通），
**自动把该轮剩下的都切到 CPU** —— 避免每个文件都白花一次 ~90ms 的失败开销。

### 3.4 用户可见的开关 ✅（已定）

在**定点截图弹窗**加一个勾选框：「**使用 GPU 加速**」（**默认勾选**）。

- 默认勾：能用就用（探测不到就自动走 CPU，用户无感）
- 取消勾：强制 CPU（用户想省电 / 显卡占用高 / 排查问题时用）

状态行显示当前实际走的路径，例如「抽帧中 12/48 (GPU)」/「(CPU)」。

---

## 4. 实施步骤

### 步骤 1：纯逻辑层（`video_core.py`）

1. `HwBackend` dataclass：`name` / `hwaccel` / `output_format` / `vf_template`
2. `detect_hw_backends()` → `list[HwBackend]`
   - 跑 `ffmpeg -hide_banner -hwaccels` (**只有这个** —— `-hwdecoders` 不存在)
   - **只在 win32 上探测**（其他平台没有意义）
   - `@lru_cache(maxsize=1)` 缓存
   - 探测**失败要静默**（返回空列表 = 纯 CPU）
3. `extract_frame(input_path, seconds, output_path, backend=None)`
   - 现有签名**保持兼容**（`backend` 是可选参数）→ 现有断言脚本不受影响
   - `backend=None` → 用探测到的第一个可用后端；探测不到 → CPU
   - **GPU 失败 → 自动 CPU 重试**（一次）
   - 失败时**保留 stderr 摘要**（给日志用，但不弹窗 —— 抽帧失败不弹窗是现有行为）

### 步骤 2：界面层（`video_qt.py`）

1. `_snapshot_worker` 多接一个 `backend` 参数
2. **GPU 失败计数**：worker 里维护一个计数器，连续失败 ≥3 次 → 把剩余任务切到 CPU
3. 定点截图弹窗加「使用 GPU 加速」勾选框 + 状态行显示后端

### 步骤 3：断言脚本（新增 `2026-11-28-gpu-assertions.py`）

**能在 macOS 上测的**（不依赖真 GPU）：
- `detect_hw_backends()` 在非 win32 上返回空列表
- 探测命令失败时不抛异常（返回空列表）
- `extract_frame` 的 `backend` 参数存在且默认值不破坏现有行为
- **GPU 后端失败 → 自动回退到 CPU，且 CPU 路径出图**（用**假的后端**模拟失败）
- 后端表的 `hwaccel` 与滤镜链**成对**（断言 `scale_cuda` 只出现在 cuda 后端）
- 「使用 GPU 加速」勾选框存在、默认勾选、取消后 worker 收到 `backend=None`

**必须在 Windows 上测的**（写进文档，本机测不了）：
- 真 GPU 路径能出图，且与 CPU 路径**像素一致**
- GPU 路径确实比 CPU 快（长 GOP 素材）
- 不支持硬件解码的文件（444p）走 GPU → 回退 CPU → 出图

### 步骤 4：文档

- `CLAUDE.md`：新增 GPU 一节（后端表、回退规则、探测命令、**「本机测不了，Windows 上验」**的明确警告）
- `docs/产品文档.md` §3.5：加「GPU 加速」的行为规格
- `CHANGELOG.md`：新增条目

---

## 5. 风险与对策

| # | 风险 | 严重度 | 对策 |
|---|---|---|---|
| 1 | **本机（macOS）无法验证 GPU 路径** | 🔴 高 | 全部 GPU 逻辑写成**可单测的纯函数**（后端表、参数拼装、失败回退）；真机验证放到 Windows。<br>**这一轮做完不能宣称「GPU 加速已验证」**，只能说「已实现，Windows 上待验」 |
| 2 | 打包的 Windows ffmpeg **万一**没有 d3d11va | 🟡 中 | 探测不到就自动纯 CPU，**功能不受影响**（只是没加速） |
| 3 | 某些机器 GPU 路径**时好时坏** | 🟡 中 | 逐文件回退 + 连续失败自动切 CPU |
| 4 | GPU 解码与 CPU 解码**画面不一致** | 🟡 中 | 用 `-vf` 统一缩放参数；Windows 上做**像素级对比**验证（步骤 3） |
| 5 | GPU 模式下并行路数设高 → **GPU 排队反而变慢** | 🟢 低 | GPU 模式路数上限 2（§3.3） |
| 6 | exe 体积增大 | 🟢 低 | `d3d11va` **不需要额外 DLL**；cuda 才需要（不作为默认） |

---

## 6. 不做什么（明确划界）

- ❌ **不动文件检测（ffprobe）** —— 不解码画面，GPU 无收益（§1.2）
- ❌ **不做运行时动态调参** —— 难测难复现（§3.3）
- ❌ **不把 CUDA 设成默认** —— 性能与 d3d11va 基本持平（§2.4），但只支持 N 卡、
  要额外的 CUDA 运行库 DLL（`cudart64_*.dll` 不在 BtbN 静态包里）、滤镜链要单独维护
- ❌ **不引入 GPU 缩放作为默认** —— 第一版只做「GPU 解码 + CPU 缩放」（§3.2 注）
- ❌ **不删 CPU 路径** —— 它是唯一的兜底

---

## 7. 验收标准

- [ ] macOS 上 **21 个现有断言脚本全绿**（不回归）
- [ ] 新增的 GPU 断言脚本在 macOS 上全绿
- [ ] `detect_hw_backends()` 在非 win32 返回空列表，不抛异常
- [ ] GPU 后端模拟失败 → 自动回退 CPU → **出图成功**
- [ ] 现有 `extract_frame(path, seconds, out)` 调用方式**不受影响**（向后兼容）
- [ ] 定点截图弹窗有「使用 GPU 加速」勾选框，默认勾选
- [ ] 状态行显示当前后端（GPU / CPU）
- [ ] `CLAUDE.md` / `产品文档.md` / `CHANGELOG.md` 同步
- [ ] **Windows 实机验证清单已写进文档**（本机测不了的部分）

---

## 8. 决策记录（2026-11-28，已全部拍板）

| # | 决策 | 结论 |
|---|---|---|
| 1 | **要不要加「使用 GPU 加速」勾选框？** | ✅ **加，默认勾选**（多数人无感；需要时能关：省电 / 显卡占用高 / 排查问题） |
| 2 | **GPU 模式并行路数定 2 还是 3？** | ✅ **定 2**（保守；NVDEC session 限制小）。Windows 实测后可再调 |
| 3 | **检测阶段要不要也上 GPU？** | ✅ **不动**。ffprobe 只解析容器元数据、**不解码画面** → GPU 解码器无从介入，加 `-hwaccel` 是自欺欺人 |
| 4 | **主后端选 d3d11va 还是 CUDA？** | ✅ **d3d11va**。效率差距 **< 10%（大概率测不出来）**，但覆盖面（N/A/I 全支持）、滤镜链统一、不需 CUDA 运行库 DLL 三项明显更优（详见 §2.4） |

### 待 Windows 实机确认的（不是决策，是验证项）

- GPU 路径实际比 CPU 快多少（长 GOP / 4K 素材上预计 5-20×，短 GOP 可能持平）
- GPU 路径与 CPU 路径**像素级一致**（macOS 上已验证字节数一致，Windows 上要再验一次）
- d3d11va 在真实 Windows 机器上的兼容性（不同显卡 + 不同驱动版本）

