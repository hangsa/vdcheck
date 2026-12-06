# 人物海报 —— 优化 spec

> **依据**：[`人物海报优化方案.md`](人物海报优化方案.md)（审查核对 + 设计取舍）
> **施行计划**：[`人物海报优化实施计划.md`](人物海报优化实施计划.md)（任务分解 + 闸门）
> **现状说明**：[`人物海报.md`](人物海报.md)
> **状态**：待实施。规格里的每一条都带 **断言 id**，实施时按 id 写断言脚本。

---

## 0. 怎么读这份 spec

- 每条规格都有 **断言 id**（`P1-xxx` / `P2-xxx` / `P3-xxx`），断言脚本按 id 命名，
  失败时能一眼看出是哪条规格被违反。
- 标 **〔暂定〕** 的数值是**可以翻转的**（阈值类），翻转时要同步改断言脚本。
- 标 **〔已定〕** 的是**行为契约**，改动要重新走一遍评审。

### 0.1 决策记录（2026-12-05）

| # | 决策 | 取舍 | 备注 |
|---|---|---|---|
| D1 | 闭眼判据 | **主体那张脸闭眼就拒**（= 审查选项 b） | 用户原话是「全都闭眼」，那是**更松**的规则；选项 (c) 在逻辑上**等价于 (b)**（全员闭 ⇒ 主体也闭） |
| D2 | 主体性判据 | **景别（脸高占画面高）**，零依赖 | 〔已定〕分档 0.08 / 0.36 / 0.54。**用户 2026-12-05 明确：「不需要特写海报」** → 特写档要**严惩**（0.20 / 0.05），不是轻扣 |
| D3 | 黑边 | 指标按有效画面算；**出图裁不裁做成开关，默认关** | 裁了画面比例会变 |
| D4 | 台标 / 水印 | 算「画面不干净」 | 〔暂定〕本期只识别 + 标注，不做自动裁角 |
| D5 | 采样率滑块 | 改名为「**粗筛**采样率」，精筛固定 8 fps | |
| D6 | 评测集 | **需要用户素材** → Phase 0 卡在素材上；**Phase 1 不依赖它** | 阈值取值要等 Phase 0 |

### 0.2 不变量（改动时不能破坏）

1. `import video_poster` **在没装 OpenCV 的机器上也必须成功**。
2. 人物海报**只能**通过 `video_core.no_window_kwargs()` 起子进程（Windows 不弹黑框）。
3. `poster_filename` 的扩展名必须与实际编码器一致（`.jpg` ↔ mjpeg）。
4. 采样用 `-vf fps=N:round=up`（`round=near` 会让评分帧和海报不是同一帧）。
5. 输出目录**只在真正写文件时**创建；扫描 / 浏览 / 打开面板一律不建目录。
6. `analyze_video` 的 `cancel_event` 每 32 帧查一次（取消延迟 < 0.2 秒）。

### 0.3 实测基线（2026-12-05 · 3 段真实素材）

素材：3 段古装剧，1920×1080 / 25fps / 142~150 秒 / 38~42 Mbps（原始文件）。
脚本：`docs/superpowers/specs/2026-12-05-poster-eval-assertions.py`。

| 指标 | 实测 | 说明 |
|---|---|---|
| 平均耗时 | **6.3 秒/段** | 100 帧采样 + 检测 + 打分 |
| 人脸检出率 | **82%**（320）/ 85%（640） | 640 只多救回 4% → 升到 640 的收益很小 |
| 相关性分布 | 中位 0.44~0.64；**< 0.4 的占 39%** | 1 fps 抽样在剧集里相邻帧差得多 |
| **转场过滤后剩** | 41 / 44 / 25 帧（有脸的 30%~53%） | 现行 `is_scene_cut(0.7)` 扔掉近一半 |
| **再剔字幕后剩** | **8 / 8 / 8 帧** | ⚠️ **候选池被砍到只剩 19%~32%** |
| 出图的景别 | **特写 9 / 9** | 主体性「脸越大分越高」的直接后果 |
| 分数打满 | 4/9 = 44% | clamp 吃掉了排序 |
| 糊帧 | 2/9 = 22% | 主体区域 Laplacian < 100 |
| 出图带字幕 | 0/9（>0.5 门槛） | 但边界上有**双向错误**（见下） |

**三个必须在实施时处理的实测结论**：

1. **「排除字幕」把候选池砍到 8 帧** —— 而在 ±1 秒的窗口里用 8 fps 重采样，
   实测有 **1~16 帧**（中位约 7）是**无字幕**的：
   | 窗口 | 8fps 抽到的帧 | 无字幕的帧 |
   |---|---|---|
   | clip01 @30.3s | 16 | **10** |
   | clip01 @63.6s | 16 | 6 |
   | clip03 @25.5s | 16 | **12** |
   | clip03 @30.3s | 16 | 1 |
   → **Phase 2 的两阶段不是可选优化，而是「字幕要求」唯一可行的解法**：
   1 fps 下看不见的间隙，8 fps 下全都露出来了。
2. **字幕分在真实素材上双向出错**（门槛 0.5 附近）：
   - **误判有字幕**：clip02 @63.6s 字幕分 **0.42**，但画面**干净** → 被白白踢掉
   - **漏判有字幕**：clip03 @65.5s 字幕分 **0.46**，画面**有字** → 被选进出图
   → `SUBTITLE_EXCLUDE_LIMIT` 和 `SUBTITLE_PENALTY` **必须用真实素材重新标定**
     （AUC 0.944 是**合成**字幕帧上测的）。
3. **只改景别会选进「脏」画面**：clip01 @116.3s 画面正中有一个**红色系统提示框**，
   景别分高（脸小 → 0.83）而「干净度」只占 0.10 权重 → 被选中。
   → 追下去发现**「画面干净」这一项根本没在工作**（见 §1.2b）。

### 0.4 ⚠️ 最重要的一个发现：「画面干净」**从未实现**

`clutter_score()` 的除数是 **30**，而实测的**原始背景边缘密度**是
**0.000 ~ 0.084**（5% 分位 0.005 / 中位 0.029 / 95% 分位 0.063）：

| 密度 | 现行得分 `1 − d/30` | 修正后 `1 − d/0.05` |
|---|---|---|
| 0.005（干净） | **0.9998** | 0.90 |
| 0.029（典型） | **0.9990** | 0.42 |
| 0.063（乱） | **0.9979** | 0.00 |
| 0.086（最乱） | **0.9971** | 0.00 |

→ **差了两个数量级**。这一项对每一帧都贡献 0.10，**从不对任何帧做区分** ——
「画面干净」这个需求（用户的 5 条需求之一）**等于没做**。

修好之后，之前那个带**红色系统提示框**的画面（clip01 @116.3s，密度 0.086，
全场最高）干净分从 0.997 掉到 **0.000** → 会被正确地踢掉。

---

## 1. Phase 1 · 纯逻辑修正 ✅ 已实施（2026-12-05）

> 不动采样架构、不引入新依赖。全部是 `video_poster.py` 里的纯函数 + 一处数据结构。

### 1.1 主体性：面积占比 → 景别

**为什么**：脸框面积在横屏 16:9 下最多占画面 42%，**够不到 50% 的上限**；
而真正在打分的下限 3%（= 脸高 26.7%）把全身 / 中景打死。主体性现在
**随脸变大而单调升高**，跟「别选怼脸」正好相反（`人物海报优化方案.md` §2.1）。

**新常量**（`video_poster.py`）：

```python
#: 主体「脸高占画面高」的合理区间 (2026-12-05, 主体性改判**景别**)
#:
#: ⚠️ **为什么不用面积占比**: 主体框是**脸框** (`max(faces, key=area)`),
#:    脸框面积在横屏 16:9 下最多只占画面 42% —— 「面积上限 50%」永远
#:    达不到, 而「面积下限 3%」= 脸高 26.7% → **全身/中景全被打死**
#:    (实测: 全身 8% → 主体性 0.33, 怼脸 60% → 1.00)。
#:    景别 (脸高占比) 是**可达的、可解释的**, 且直接对应
#:    「这张海报能不能一眼看出是谁」。
#:
#: ⚠️ **用户 2026-12-05: 「我不需要特写海报」** → 特写档**严惩**
#:    (0.35 / 0.15), 不是轻扣。实测素材里 65% 的脸是特写,
#:    不严惩的话特写照样会赢。
SUBJECT_MIN_FACE_H_RATIO = 0.08     # 下限: 远景/全身 的分界
SUBJECT_MAX_FACE_H_RATIO = 0.36     # 上限: 特写 的分界 (超过 = 特写)
SUBJECT_SHOT_RAMP = 1.5            # 两头平滑过渡的跨度系数
SUBJECT_SHOT_MIN_FLOOR = 0.80      # 远景/全身 的**下限**分 (不是 0!)
SUBJECT_SHOT_MAX_FLOOR = 0.20      # 特写 (ramp 末端) 的分
SUBJECT_SHOT_HARD_FLOOR = 0.05     # 大特写 (脸占满整幅画面) 时的分
```

**新函数**：

```python
def shot_score(face_h_ratio: float) -> float:
    """景别分 (0~1): 脸高占画面高的比例 → 「这张海报能不能看出是谁」。

    分段 (全部用 smoothstep, **每个接缝斜率都是 0** → C¹ 连续):

    | 脸高占比 r | 区间 | 景别分 |
    |---|---|---|
    | 0 → MIN/1.5 (0.0533) | 尾段 | 0 → 0.80 (smoothstep) |
    | 0.0533 → MIN (0.08) | 斜坡 | 0.80 → 1.00 |
    | MIN → MAX (0.36) | **甜区** | **1.00** |
    | MAX → MAX×1.5 (0.54) | 斜坡 | 1.00 → 0.20 |
    | 0.54 → 1.0 | 尾段 | 0.20 → 0.05 |

    ⚠️ 下限**不是 0** —— 全身/远景是**合法的海报**, 不该打死 (旧实现
    给它 0.31, 现在给 0.80)。
    ⚠️ **特写严惩** (用户 2026-12-05: 「不需要特写海报」) → 特写最多 0.20,
       大特写只有 0.05。
    """
```

**`subject_score` 改签名**：`subject_score(face, frame_h, n_faces, rect)` ——
**去掉 `frame_w`**（面积占比不再需要它），**加上 `rect`**（有效画面区域，
黑边不算进景别的分母）。调用点只有 `frame_score` 和断言脚本。

```python
def subject_score(face: Face | None, frame_h: int, n_faces: int,
                  rect: ContentRect | None = None) -> float:
    if face is None or frame_h <= 0:
        return 0.0
    shot = shot_score(face.h / float(frame_h))
    if n_faces <= 0:      count = 0.0
    elif n_faces <= 2:    count = 1.0
    else:                 count = max(0.0, 1.0 - (n_faces - 2) * 0.25)
    return shot * 0.7 + count * 0.3
```

**预期值**（1 张脸）：

| 脸高占比 | 景别项 | 主体性 | 旧主体性（面积占比） |
|---|---|---|---|
| 5.3%（全身） | 0.800 | **0.860** | 0.313 |
| 8% | 1.000 | **1.000** | 0.331 |
| 20% | 1.000 | **1.000** | 0.497 |
| 36% | 1.000 | **1.000** | 1.000 |
| 54%（特写） | 0.200 | **0.440** | 1.000 |
| 60%（特写） | 0.193 | **0.435** | 1.000 |

**断言**：

| id | 断言 |
|---|---|
| `P1-SHOT-01` | 景别项在 5 个接缝处的斜率都 ≈ 0（C¹ 连续） |
| `P1-SHOT-02` | 脸高 5.3% → 景别项 0.80；脸高 54% → 0.20；脸高 1.0 → 0.05 |
| `P1-SHOT-03` | 脸高 8%~36% → 景别项恒为 1.0（甜区） |
| `P1-SHOT-04` | 脸高 5% 的全身镜头 → 主体性 ≥ 0.80（**旧实现 0.31**） |
| `P1-SHOT-05` | ⚠️ **特写必须输给胸像**：脸高 55% 的特写 → 主体性 ≤ 0.50（**旧实现 1.00**） |
| `P1-SHOT-06` | 脸数项不变：3 张脸比 1 张脸低 0.25 × 0.3 |
| `P1-SHOT-07` | `subject_score` 新签名收 4 个参数（`face, frame_h, n_faces, rect`；旧的 4 参 `frame_w` 调用必须 TypeError） |

### 1.2 评分函数：排序用**未截断**的分

**为什么**：现在 `(加权和 − 字幕扣分) × 时长加成` 最后 `min(1.0, …)`，而加权和的
理论上限**正好是 1.00** → 时长加成**只在质量分 < 0.667 时有效**（质量越好加成越
没用）；字幕扣分在满分帧上被压成 **0**（`人物海报优化方案.md` §2.2 / §2.3）。

**新常量**：

```python
#: 打分权重 (2026-12-05) —— 收进字典, 便于按评测集调整
#:
#: ⚠️ **干净度 0.10 → 0.20** (实测): 干净分修好之后 (见 §1.2b) 它才真的有
#:    区分度, 而「画面干净」是用户的 5 条硬需求之一 → 权重必须给够。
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

SUBTITLE_PENALTY = 0.35     # 加性扣分 (原 0.30)
DURATION_BONUS = 0.12       # 加性加成 (原「乘 1.0~1.5」)
TRANSITION_PENALTY = 0.10   # 转场/运镜的软惩罚 (原「硬过滤掉」)
```

### 1.2b 「画面干净」：除数修好 + 灵敏度

```python
#: 背景边缘密度的「满分线」—— 背景里 5% 的像素是边缘就算满分乱 (2026-12-05)
#:
#: ⚠️ **原来 30, 差了两个数量级** —— 实测密度是 0.000~0.084,
#:    除数 30 → 得分永远是 0.997~1.000 → **这一项从不对任何帧做区分**,
#:    「画面干净」这个需求**等于没做**。改成 0.05 (实测 95% 分位 = 0.063)。
CLUTTER_DENSITY_LIMIT = 0.05

def clutter_score(background_edge_density: float) -> float:
    """干净度分 (0~1): 背景边缘密度越低越干净。

    ⚠️ 边缘密度 = 主体框以外**是边缘的像素占背景的比例** (0~1)。
    """
    return max(0.0, 1.0 - min(1.0,
                              background_edge_density / CLUTTER_DENSITY_LIMIT))
```

**顺带**：干净度应该看**主体框以外**（现状如此），但主体框 = 脸框 → 身体和衣服
被算成背景。Phase 4 有了人体框再细分；本期先把**除数**修对。

**断言**：

| id | 断言 |
|---|---|
| `P1-CLEAN-01` | 密度 0.005 → 得分 ≈ 0.90；密度 0.05 → 0；密度 0.086 → 0 |
| `P1-CLEAN-02` | ⚠️ **干净分不再是常数**：两个密度差 0.03 的帧，得分差 ≥ 0.5（旧实现差 < 0.002） |
| `P1-CLEAN-03` | `CLUTTER_DENSITY_LIMIT == 0.05` |

**新 `frame_score`**：

```python
def frame_score(fs: FrameScore, frame_w: int, frame_h: int,
                portrait: bool = False, duration_norm: float = 0.0,
                rect: ContentRect | None = None) -> float:
    """给一帧打总分。

    ⚠️ **上限不截断** —— 截断会把「时长加成」和「字幕扣分」吃掉
       (见 `人物海报优化方案.md` §2.2/§2.3)。只有**下限**截到 0。
    ⚠️ `duration_norm` 是 0~1 的**归一化**时长 (旧参数 `duration_weight`
       是 1.0~1.5 的乘数) —— 参数**改名**, 含义不同, 旧调用必须改。
    """
    if fs.subject is None:
        return 0.0
    total = (SCORE_WEIGHTS['subject'] * sub
             + SCORE_WEIGHTS['sharpness'] * sharp
             + ... )
    total -= SUBTITLE_PENALTY * (fs.subtitle or 0.0)
    total += DURATION_BONUS * max(0.0, min(1.0, duration_norm))
    total -= TRANSITION_PENALTY * max(0.0, 1.0 - (fs.scene_corr or 1.0))
    return max(0.0, total)        # ← 下限截断, **上限不截断**
```

**`duration_weights` → `duration_norm`**：返回值从 1.0~1.5 改成 **0.0~1.0**
（该帧所属轨迹的时长 / 最长轨迹的时长）。函数**改名** → 旧调用必须改。

**断言**：

| id | 断言 |
|---|---|
| `P1-SCORE-01` | 质量分 0.9 + 时长归一 1.0 的帧，比质量分 0.9 + 归一 0.0 的帧**高 0.12**（旧实现只高 0.10） |
| `P1-SCORE-02` | 质量分 1.0 的帧，扣 0.35 字幕分后**严格小于**同质量分的干净帧（旧实现**完全相等**） |
| `P1-SCORE-03` | `frame_score` 的返回值**可以 > 1.0**（质量 1.0 + 加成 0.12 = 1.12） |
| `P1-SCORE-04` | 分数**不会小于 0** |
| `P1-SCORE-05` | `duration_norm` 的返回值范围是 0.0~1.0（不是 1.0~1.5） |
| `P1-SCORE-06` | 转场软惩罚：`scene_corr` 从 1.0 掉到 0.3 → 分数下降 0.07（**不是被丢弃**） |

**构图的三条检查**（审查 §3）—— 2026-12-06 已实施：

| 检查 | 判据 | 扣分 |
|---|---|---|
| **侧脸** | 见 §1.6 | ≤ 0.25 |
| **脸框被画面边缘截断** | 最近的一条边离边缘 < 画面尺寸的 **1%**（1080p 上 19 像素 / 4K 上 38 像素） | ≤ 0.15 |
| **头顶留白过多** | 脸框上沿离画面顶 > 画面高的 **12%** | ≤ 0.05 |

⚠️ 后两条都按**有效画面**（黑边裁掉后的区域）算 → 与分辨率和黑边无关。

**邻域稳定性**（2026-12-06 已实施）：精筛阶段算每帧跟**前后邻帧**的相关性，
「跟前后**都**不像」的帧是**溶帧/叠影** → 扣 ≤ 0.10。
⚠️ 取两个差异的 **min**（镜头切换时新镜头的第一帧只跟**一个**邻帧不同 →
min 小 → **不误判**）；⚠️ **窗口两端不算**（只有一个邻帧 → 数据不够）。

⚠️ **查过但决定不做的**：「清晰度算在主体区域」（审查 §4）。
实测（1054 帧真实素材）：背景边缘密度与整幅 Laplacian 相关 **0.84** → 清晰度项
与干净度项相关 **−0.78** → 两项互相抵消（两项之和的区分度 0.046，比单独任何
一项都低）。但**改成主体区域几乎没用**（相关只降到 0.715 / −0.734；而且那批
竖屏素材是带美颜滤镜的 AI 短视频，**脸本身也是软的**：整幅 45~62 vs 主体
41~47）→ **不做**（做了还要重新标 `/300` 阈值，收益为零）。

### 1.3 转场：从「淘汰项」改成「分组项 + 软惩罚」

**为什么**：现在 `usable` 里直接 `not is_scene_cut(corr)` → **每个镜头的第一帧
被丢掉**（那往往是最好的一帧），而真正的叠影/淡入淡出帧反而抓不到。

**新常量**：`SHOT_CUT_THRESHOLD = 0.55` 〔暂定〕（旧的 `is_scene_cut` 阈值 0.7
是按「宁可漏掉好画面」定的，现在用来**分组**可以宽松一点）。

> ⚠️ **实测：0.55 分得太碎** —— 100 个采样帧被分成 **38 / 46 / 62** 个「镜头」
> （剧集 100 秒里真实切换大约 15~25 次）。分组只用于**多样性**（一个镜头最多
> 出一张），切碎了顶多让这条规则变松，不会出错 → **阈值不急着重标**。

**新函数**：

```python
def build_shots(frames: list[FrameScore]) -> None:
    """就地给每帧写 `shot_id` —— 镜头分组 (2026-12-05)。

    与上一帧的相关性 < `SHOT_CUT_THRESHOLD` → 开一个新镜头。

    ⚠️ **必须在「全采样序列」上调用**, 不是在候选池上!
       实测: 在候选池上分组 → 候选是稀疏的 (散布在时间轴上), 中间那些
       「切换点」根本不在池子里 → 整段被算成 1 个镜头 → 「一个镜头最多
       一张」把候选池压到只剩 1 张 → **每个视频只出 1 张海报**。
       → 在 `analyze_video` 里, 对**全部采样帧**先分组, 候选帧继承 `shot_id`。

    ⚠️ **不再用它淘汰帧** —— 以前 `is_scene_cut` 把「每个镜头的第一帧」
    直接丢掉, 而那恰恰是好画面。现在只用来**分组** (去重时「一个镜头
    最多出一张」)。
    """
```

**删除**：`is_scene_cut()`（被 `build_shots` 取代）。`video_core` 的 seam 列表
和 `CLAUDE.md` 同步更新。

**断言**：

| id | 断言 |
|---|---|
| `P1-SHOT-10` | `build_shots` 把相关性 0.9 / 0.9 / 0.3 / 0.9 的四帧分成 2 个镜头 |
| `P1-SHOT-11` | **转场帧不再被淘汰**：`scene_corr=0.2` 的帧仍在候选池里 |
| `P1-SHOT-12` | `is_scene_cut` 不再存在（`hasattr(vp, 'is_scene_cut') is False`） |
| `P1-SHOT-13` | ⚠️ **镜头分组在候选池上做会把池压到 1 张** → 断言「分组必须在全采样序列上做」：给一段 10 帧、只在第 5 帧处切换的序列，候选只取第 1 和第 10 帧 → 两帧必须属于**不同**的 `shot_id` |

### 1.4 去重：先分镜头 + 最小时间间隔

**新常量**：`DEDUP_MIN_INTERVAL = 3.0`（秒）〔暂定〕。
`DEDUP_METRIC_PX = 20` / 面积比 1.35 **保留**（同镜头内用）。

**改动**：

```python
def frames_similar(a: FrameScore, b: FrameScore,
                    min_interval: float = DEDUP_MIN_INTERVAL) -> bool:
    """两帧是不是「几乎一样」。

    ⚠️ **删掉了旧的「时间差 < 0.5 秒」分支** —— 采样间隔恒为 1/采样率,
       在 ≤2 帧/秒 下那个分支**永远不触发** (死代码)。现在用
       `DEDUP_MIN_INTERVAL` (3 秒) 作为**真正的**最小间隔。
    """
    if a.subject is None or b.subject is None:
        return False
    if abs(a.timestamp - b.timestamp) < min_interval:
        return True
    ... 主体位移 (960 画布) + 面积比 (不变)
```

### ⚠️ 多样性必须在**候选池**上做，不是选片的时候

**实测踩到的坑**：先按分数取 top-50，再在选片时「一个镜头最多一张」→
**每个视频只出 1 张海报**。原因是 top-50 全被**同一个场景**占满
（剧集里一个长对话场景就是几十帧）。

**正确做法**：在**切候选池之前**先按镜头摊平 ——

```python
# analyze_video 里, 切 max_candidates **之前**:
best_per_shot: dict[int, FrameScore] = {}
for fs in pool:                       # pool = 排除后的候选
    cur = best_per_shot.get(fs.shot_id)
    if cur is None or fs.score > cur.score:
        best_per_shot[fs.shot_id] = fs
pool = sorted(best_per_shot.values(), key=lambda s: s.score, reverse=True)
candidates = pool[:max_candidates]
```

→ 候选池天然**一个镜头一张**，后面 `select_best` 只要再加「最小时间间隔」。

```python
def select_best(scored, limit=3, ...) -> list[FrameScore]:
    ...
    for cand in ordered:
        if len(chosen) >= limit:
            break
        if any(frames_similar(cand, c) for c in chosen):
            continue
        chosen.append(cand)
```

> ⚠️ **跨镜头时不要再用几何判据**（主体位移 + 面积比）—— 不同镜头里同样居中的
> 脸会被判成重复，把好画面白白扔掉（实测：clip02 的 8 个候选里有 6 个是
> 同一张脸的不同镜头）。跨镜头**只查最小时间间隔**。

**断言**：

| id | 断言 |
|---|---|
| `P1-DEDUP-01` | 同一镜头（`shot_id` 相同）的两帧 → 候选池里只留一张 |
| `P1-DEDUP-02` | 时间差 2 秒 → 判相似（新的 3 秒最小间隔生效） |
| `P1-DEDUP-03` | 时间差 4 秒 + 主体没动 + 面积比 1.0 → 判相似（位移/面积规则仍在） |
| `P1-DEDUP-04` | 4K 下位移 40 px → 仍判相似（`DEDUP_METRIC_PX` 的行为不变） |
| `P1-DEDUP-05` | 「时间差 < 0.5 秒」的旧死代码**不再存在于实现里** |
| `P1-DEDUP-06` | ⚠️ **多镜头候选不被误杀**：三个不同 `shot_id`、主体位置几乎相同的候选 → 三个都留下（跨镜头只查时间间隔） |
| `P1-DEDUP-07` | ⚠️ **一个场景不会霸占候选池**：50 帧里 45 帧属于同一镜头 → 候选池里该镜头只留 1 张 |

### 1.5 字幕：兜底改「最不坏」

**为什么**：现在的兜底是「全被排除就退回全部」→ 会输出带字幕的海报，而
「无字幕」是硬需求。

**新常量**：`SUBTITLE_FALLBACK_MARGIN = 0.15`〔暂定〕。

> ⚠️ **实测：门槛 0.5 在真实素材上双向出错**（§0.3）——
> 误判有字幕 (0.42，画面干净) + 漏判有字幕 (0.46，画面有字)。
> → `SUBTITLE_EXCLUDE_LIMIT` 要用真实素材重标；**连续分比开关可靠**
> （实测干净帧 0.00~0.42，带字幕帧 0.46~0.97，中间只有 0.42~0.46 这一段重叠）。

```python
def exclude_subtitle_frames(frames: list[FrameScore],
                            limit: float = SUBTITLE_EXCLUDE_LIMIT
                            ) -> list[FrameScore]:
    """踢掉「字幕分」超线的帧。

    ⚠️ **兜底改成「最不坏」** (2026-12-05): 以前是「全被踢光就退回全部」
    —— 那会**输出带字幕的海报**, 而「无字幕」是硬需求。现在退回
    **字幕分最低的一批** (最低分 + `SUBTITLE_FALLBACK_MARGIN` 以内),
    并给它们打上 `subtitle_suspect` 标记 → UI 上标注「可能含字幕」。
    """
    kept = [f for f in frames if f.subtitle <= limit]
    if kept:
        return kept
    if not frames:
        return []
    best = min(f.subtitle for f in frames)
    fallback = [f for f in frames if f.subtitle <= best + SUBTITLE_FALLBACK_MARGIN]
    for f in fallback:
        f.subtitle_suspect = True
    return fallback
```

**断言**：

| id | 断言 |
|---|---|
| `P1-SUB-01` | 全部超线 → 返回的帧**全是字幕分最低的那批**，且**都带 `subtitle_suspect`** |
| `P1-SUB-02` | 全部超线 → 返回的帧**不是全部**（不再是「退回全部」） |
| `P1-SUB-03` | 有干净帧 → 行为不变（只踢超线的，不标记 suspect） |
| `P1-SUB-04` | `SUBTITLE_PENALTY` 改成 0.35（断言里写死） |

### 1.6 闭眼：主体脸 + 同人归一化

**新字段**：`FrameScore.eye_openness: float | None` —— 主体**两只眼睛里更闭的那只**
的睁度（`min(ro, lo)`；判不出 = `None`）。

**为什么存 min**：现有规则是「两只都闭才算」，等价于 `min < 阈值`。

**新常量**：

```python
EYE_CLOSED_THRESHOLD = 0.04   # 绝对下限 (待 Phase 0 重标)
EYE_RELATIVE_RATIO = 0.35     # 相对下限: 低于「该人 p90 的 35%」也算闭
```

**新函数**：

```python
def subject_eyes_closed(cv2, bgr, face: Face) -> bool:
    """主体这张脸是不是闭着眼 (两只都闭)。

    ⚠️ **从「画面里所有人脸都闭」改成「主体这张脸闭」** (2026-12-05):
    旧的 `frame_eyes_closed` 是 `all(...)` → 「主角闭眼 + 路人睁眼」
    会被放行。主体已经是 `max(faces, key=area)`, 直接用它即可。
    """

def apply_eye_normalization(frames: list[FrameScore],
                            tracks: list[Track]) -> None:
    """按「此人自己的睁度 90 分位」归一化, 就地写 `frames[i].eyes_closed`。

    判定: `openness < min(EYE_CLOSED_THRESHOLD, EYE_RELATIVE_RATIO × p90)`
    —— 取**更小**的那个: 天生小眼睛/半闭眼的人门槛更低 (不会被天天被拒),
    眼睛大的人门槛更严 (比通用下限还严)。

    ⚠️ **写成 `max` 就把「按本人归一化」整个作废了** —— `max` 的结果永远
    ≥ 0.04 (通用下限) → 小眼睛的人跟用绝对阈值没区别, 大眼睛的人反而
    被放松。代码里是 `min` (见 `video_poster.apply_eye_normalization`)。

    ⚠️ 样本 < 10 个的轨迹 → 只用绝对阈值 (p90 不可靠)。
    """
```

**保留**：`frame_eyes_closed`（旧的「所有人脸都闭」版本）—— 2026-12-06 复查：
函数还在 `video_poster.py` 里，断言脚本还在用它，所以**没删**。但**流水线
不用它**（用 `subject_eyes_closed`）。
`face_eyes_closed` 保留（单脸判据，内部实现不变）。

**断言**：

| id | 断言 |
|---|---|
| `P1-EYE-01` | 主体闭眼 + 路人睁眼 → **判闭眼**（旧实现：不算） |
| `P1-EYE-02` | 主体睁眼 + 路人闭眼 → 不算闭眼 |
| `P1-EYE-03` | 判不出（无关键点）→ 不算闭眼（保守） |
| `P1-EYE-04` | 同人归一化：一个天生睁度只有 0.02 的人，若其 p90 = 0.03 → **不算闭眼**（相对下限 0.0105 < 0.02） |
| `P1-EYE-05` | 样本 < 10 的轨迹 → 只用绝对阈值 |

### 1.7 命名与输出

```python
def poster_filename(base_name: str, index: int) -> str:
    """海报文件名: `{视频名}_p{N}.jpg`

    ⚠️ `_best` → `_p` (2026-12-05): 它是「第 N 张」, 不是「最佳」。
    """
    from video_core import safe_base_name
    return f'{safe_base_name(base_name)}_p{index}.jpg'
```

**worker 改用「文件名主干」当基础名**（不再用元数据 title）：

```python
# 旧: base = os.path.splitext(info.title)[0]
base = os.path.splitext(os.path.basename(info.full_path))[0] or 'video'
```

**为什么**：剧集的元数据 title 常常整季一样 → 同批里两个视频撞名 →
第二张变成 `剧名_best1_1.jpg`（**集数和海报序号混在一起**）。文件名主干自带集号。

**`video_core.safe_base_name` 补 Windows 保留名**：

```python
_WINDOWS_RESERVED = ({'CON', 'PRN', 'AUX', 'NUL'}
                     | {f'COM{i}' for i in range(1, 10)}
                     | {f'LPT{i}' for i in range(1, 10)})
# 洗完的名字大写后落在保留名里 → 前面加一个下划线 ('_CON')
```

**断言**：

| id | 断言 |
|---|---|
| `P1-NAME-01` | `poster_filename('剧名', 2)` == `'剧名_p2.jpg'` |
| `P1-NAME-02` | 剧集两集同名元数据 → 两批输出**不撞名**（用文件名主干） |
| `P1-NAME-03` | `safe_base_name('CON')` → `'_CON'`（Windows 保留名） |
| `P1-NAME-04` | `safe_base_name('AC/DC')` → `'AC_DC'`（原有行为不变） |

### 1.8 UI（Phase 1 只改两处）

| 改动 | 位置 |
|---|---|
| 「采样:」滑块改名为「**粗筛采样**:」，tooltip 补一句「精筛阶段固定 8 帧/秒」 | `PosterPanel._build` |
| 预览槽位加「**可能含字幕**」角标（`FrameScore.subtitle_suspect`） | `PosterPanel._paint_row` |

### 1.9 数据结构变更（`FrameScore`）

```python
@dataclass
class FrameScore:
    ...  # 现有字段不动
    shot_id: int = 0              # 新增: 镜头编号 (build_shots 写)
    eye_openness: float | None = None   # 新增: 主体更闭那只眼的睁度
    subtitle_suspect: bool = False      # 新增: 兜底选出来的 (可能含字幕)
```

---

## 2. Phase 2 · 两阶段采样 ✅ 已实施（2026-12-05）

### 2.1 精筛窗口

```python
#: 精筛阶段: 候选邻域的半宽 (秒)
FINE_SPAN_SECONDS = 1.0
#: 精筛阶段的采样率 (帧/秒)
FINE_FPS = 8.0
#: 精筛的候选个数
FINE_CANDIDATES = 12

def iter_window_frames(video_path: str, center_seconds: float,
                        span: float = FINE_SPAN_SECONDS,
                        fps: float = FINE_FPS,
                        meta: VideoMeta | None = None):
    """抽 `center ± span` 的窗口, **原始分辨率**, 逐帧 yield (ts, frame)。

    ⚠️ **必须原分辨率** —— 实测: 睁度判据在 960 宽缩略图上与原图
    **不一致 2/9** (有一帧原图 0.0198「闭」在 960 上读成 0.1587「睁」)。
    """
```

**成本**（实测，1080p）：一个 2 秒 @10fps 窗口 **0.15 秒**；20 个候选共
**2.24 秒**。4K 估计 4~5 倍。

### 2.2 精筛判据

对窗口里的每一帧：

1. 人脸检测（**输入 640**，比粗筛的 320 准）—— **级联**：粗筛已有脸且够大的
   帧**复用粗筛结果**，只有无脸 / 脸很小的帧才升级
2. 字幕分（**原分辨率**）
3. 睁度（**原分辨率**）
4. 邻域稳定性：与前后邻帧都相似 → 不稳定（叠影/运镜）的帧扣分
5. 按 §1.2 的公式打分 → 取窗口内**最优的一帧**作为该候选的最终帧

### 2.3 出图：帧**精确对齐**（顺带解决老问题）

**精筛阶段手里已经有那一帧的原分辨率像素** → **直接写盘**，不再 `extract_frame_at`
按时间戳 re-seek。

- ✅ **被评分的帧和存下来的海报是同一帧**（构造上保证，不是靠 `round=up` 凑）
- ✅ 每张海报**少一次 ffmpeg 调用**（Windows 上少一个黑框）
- ⚠️ 编码从 ffmpeg 的 `-c:v mjpeg -q:v 2` 改成 `cv2.imencode('.jpg', …,
  [cv2.IMWRITE_JPEG_QUALITY, 95])` —— 画质等价，**扩展名与编码器仍然要一致**

**保留** `extract_frame_at()`（没有精筛结果时的兜底路径 + 断言脚本依赖）。

### 2.4 UI

- 状态行加一个阶段：**精筛**（现在是 分析 / 选片 / 出图）
- 「可能含字幕」角标在 Phase 1 已有，Phase 2 补上「精筛后仍带字幕」的情况

**断言**：

| id | 断言 |
|---|---|
| `P2-WIN-01` | 精筛窗口的帧是**原始分辨率**（与源视频同宽） |
| `P2-WIN-02` | 精筛选出的帧**就是写盘的那一帧**（逐像素相等） |
| `P2-WIN-03` | 粗筛无脸的帧 → 精筛升级到 640 检测 |
| `P2-WIN-04` | 精筛后挑出的帧，睁度 ≥ 同窗口内的其他帧（邻域取最大） |
| `P2-WIN-05` | 取消（`cancel_event`）在精筛阶段同样生效 |

---

## 3. Phase 3 · 黑边 + 工程细节

### 3.1 黑边

```python
@dataclass
class ContentRect:
    """有效画面区域 (黑边之外的部分)。"""
    x: int = 0
    y: int = 0
    w: int = 0
    h: int = 0

    @property
    def valid(self) -> bool:
        return self.w > 0 and self.h > 0


def detect_content_rect(video_path: str,
                        frame_size: tuple[int, int] | None = None
                        ) -> ContentRect | None:
    """跑一次 cropdetect, 返回有效画面区域。

    ⚠️ **函数名 2026-12-06 从 `detect_black_bars` 改成 `detect_content_rect`**
    —— 返回的是 dataclass 不是 tuple, 而且「内容区域」比「黑边」准确
    (左右也可能有黑边)。

    成本: 实测 0.27 秒 / 300 帧 (1080p)。
    """
```

- **构图中心、占比、边缘密度**都按有效画面算
- 出图时**可选**裁掉黑边（界面开关，**默认关**，见 D3）

### 3.2 工程细节

| 项 | 规格 |
|---|---|
| **采样管道** | `-vf fps=N:round=up,scale=960:-2 -f rawvideo -pix_fmt bgr24` → **定长读取**，省掉 JPEG 编解码（8.3 ms/帧）且分析的是**无损**像素。管道流量 ~60 KB/帧 → ~1.5 MB/帧（1 fps 时 1.5 MB/s） |
| **帧对齐** | 从 ffprobe 读容器的 `start_time`，加到每个时间戳上 → 修掉「非 0 起始」的对不齐 |
| **JPEG 切帧措辞** | 文档要写准：JPEG 的**熵编码段**才做字节填充，APPn 段不做 → 「FFD9 只可能出现在帧尾」是**过头**的表述 |
| **隔行源** | ffprobe 的 `field_order` 非 progressive → 加 `yadif` |
| **非方形像素** | `setsar=1` + 按显示宽高比缩放 |
| **HDR (PQ/HLG)** | 检测到就 `zscale=…:tonemap=hable`（**先确认打包的 ffmpeg 带 zscale**） |
| **GPU 基准** | **作废上次结论** —— 上次把 `hwdownload` 排在 `fps` 之前 → 每帧都回传。正确做法是 `fps` 在 `hwdownload` 之前（只回传 1/N）。**必须在 Windows + d3d11va 上重测** |

---

## 4. Phase 4 · 备选（只定接口，不在本期实施）

| 能力 | 方案 | 代价 | 备注 |
|---|---|---|---|
| 主角聚类 | `cv2.FaceRecognizerSF` + 聚类 | SFace 模型 **37 MB** | 解决「换人被并成一条」「群戏永远选脸大的」 |
| 人体框 | YOLO person ONNX（`cv2.dnn` 跑，零新 pip 依赖） | 模型 6~13 MB + 后处理 | 有了它「人物面积占比 50%」才有意义 |
| OCR 字幕检测 | RapidOCR / PaddleOCR DBNet | +30 MB + onnxruntime | 连续分的排序能力（AUC 0.944）已覆盖大部分收益 |

---

## 5. 断言清单（汇总）

⚠️ **2026-12-06 更正**：下面这张表原先写的 4 个脚本名是**规划时的名字**，
实现时拆开/改名了 —— 那 4 个文件**从来没存在过**。下表是**实际存在的文件**。

| 阶段 | 脚本 | 覆盖 |
|---|---|---|
| Phase 1 | `docs/superpowers/specs/2026-12-02-poster-assertions.py` | §1.1 景别 / §1.2 评分 / §1.3 镜头分组 |
| Phase 1 | `.../2026-12-05-poster-score-assertions.py` | §1.2 评分（加性加成 / 不截断 / 字幕扣分 / 干净度除数）|
| Phase 1 | `.../2026-12-05-poster-shots-dedup-assertions.py` | §1.3 + §1.4 镜头分组 + 去重 |
| Phase 1 | `.../2026-12-05-poster-subtitle-assertions.py` | §1.5 字幕（检测 / 扣分 / 排除 / 兜底）|
| Phase 1 | `.../2026-12-05-poster-eye-closed-assertions.py` | §1.6 闭眼（判主体脸 / 排除 / 兜底 / 关键点）|
| Phase 1 | `.../2026-12-05-poster-eye-norm-assertions.py` | §1.6 同人归一化 |
| Phase 1 | `.../2026-12-05-poster-naming-assertions.py` | §1.7 命名 |
| Phase 1 | `.../2026-12-05-poster-profile-assertions.py` | 侧脸判据（2026-12-05 用户看图后加的）|
| Phase 2 | `.../2026-12-05-poster-fine-stage-assertions.py` | §2 精筛 |
| Phase 3 | `.../2026-12-05-poster-blackbar-assertions.py` | §3.1 黑边 |
| Phase 3 | `.../2026-12-05-poster-source-spec-assertions.py` | §3.2 源素材规格 |
| 补充 | `.../2026-12-06-poster-composition-stability-assertions.py` | 构图两条检查 + 邻域稳定性 |
| 补充 | `.../2026-12-06-poster-p0-fixes-assertions.py` | 三个 P0 的修复 + 粗筛精筛共用判据 + `iter_window_frames` |
| 工程 | `.../2026-12-05-no-console-window-assertions.py` | Windows 上别弹 ffmpeg 控制台窗口 |
| Phase 0 | `.../2026-12-05-poster-eval-assertions.py` | 评测脚本（不是断言） | 见实施计划 |

**每个阶段的脚本必须独立可跑**（`QT_QPA_PLATFORM=offscreen python3 <脚本>` → 退出码 0）。

### 5.1 断言 ID 的可追溯性（2026-12-06 补）

⚠️ **本文档里的断言 ID（`P1-SHOT-01`…）原先一个都没落到脚本里** —— 它们
只是文档里的编号，`docs/superpowers/specs/` 里搜不到。下表是 **ID → 实际
断言位置** 的对照（断言本身在脚本里没有写 ID，靠**行为**对上）：

| ID 前缀 | 落在哪个脚本 |
|---|---|
| `P1-SHOT-*` | `2026-12-02-poster-assertions.py`（景别分档 / 主体性）|
| `P1-CLEAN-*` | `2026-12-02-poster-assertions.py` + `2026-12-05-poster-score-assertions.py`（干净度除数）|
| `P1-SCORE-*` | `2026-12-05-poster-score-assertions.py` |
| `P1-DEDUP-*` | `2026-12-05-poster-shots-dedup-assertions.py` |
| `P1-SUB-*` | `2026-12-05-poster-subtitle-assertions.py` |
| `P1-EYE-*` | `2026-12-05-poster-eye-closed-assertions.py` + `...-eye-norm-assertions.py` |
| `P1-NAME-*` | `2026-12-05-poster-naming-assertions.py` |
| `P2-WIN-*` | `2026-12-05-poster-fine-stage-assertions.py`（窗口）+ `2026-12-06-poster-p0-fixes-assertions.py`（`iter_window_frames` 本身）|
| `P3-BAR-*` | `2026-12-05-poster-blackbar-assertions.py` |

> **下一步（可选）**：把这些 ID 写进脚本的断言名里，做到「文档里的编号 ↔ 脚本里
> 的一行」双向可查。现在靠行为对照，已经能查，但费劲。

---

## 6. 常量总表（改完后的最终值）

| 常量 | 值 | 阶段 | 说明 |
|---|---|---|---|
| `SUBJECT_MIN_FACE_H_RATIO` | 0.08 | P1 | 旧 `SUBJECT_MIN_AREA_RATIO` 删除 |
| `SUBJECT_MAX_FACE_H_RATIO` | 0.36 | P1 | 旧 `SUBJECT_MAX_AREA_RATIO` 删除 |
| `SUBJECT_SHOT_RAMP` | 1.5 | P1 | |
| `SUBJECT_SHOT_MIN_FLOOR` | 0.80 | P1 | |
| `SUBJECT_SHOT_MAX_FLOOR` | 0.20 | P1 | |
| `SUBJECT_SHOT_HARD_FLOOR` | 0.05 | P1 | |
| `SHOT_CUT_THRESHOLD` | 0.55 | P1 | 旧 `is_scene_cut` 的 0.7 删除 |
| `DEDUP_MIN_INTERVAL` | 3.0 | P1 | |
| `SUBTITLE_PENALTY` | 0.35 | P1 | 原 0.30 |
| `SUBTITLE_FALLBACK_MARGIN` | 0.15 | P1 | |
| `CLUTTER_DENSITY_LIMIT` | **0.05** | P1 | ⚠️ **原来 30, 差两个数量级** → 干净度这一项一直是常数 |
| `SCORE_WEIGHTS['cleanliness']` | **0.20** | P1 | 原 0.10（修好除数后才有区分度） |
| `SCORE_WEIGHTS['contrast']` | **0.05** | P1 | 原 0.10（实测区分度弱） |
| `SCORE_WEIGHTS['brightness']` | **0.10** | P1 | 原 0.15 |
| `DURATION_BONUS` | 0.12 | P1 | 旧「乘 1.0~1.5」删除 |
| `TRANSITION_PENALTY` | 0.10 | P1 | 旧「硬过滤」删除 |
| `PROFILE_EYE_RATIO_MAX` / `_MIN` | 0.28 / 0.18 | P1b | 侧脸：眼距/脸宽 |
| `PROFILE_NOSE_MOUTH_MIN` / `_MAX` | 1.40 / 2.20 | P1b | 侧脸：鼻-嘴距/眼距 |
| `PROFILE_PENALTY` | 0.25 | P1b | 侧脸扣分 |
| `EYE_RELATIVE_RATIO` | 0.35 | P1 | |
| `EYE_CLOSED_THRESHOLD` | 0.04 | P1 | 〔暂定〕Phase 0 重标 |
| `FINE_SPAN_SECONDS` | 1.0 | P2 | |
| `FINE_FPS` | 8.0 | P2 | |
| `FINE_CANDIDATES` | 12 | P2 | 规划时写的 20 → 实测 **20 次邻域重采样太慢**, 12 张够填满「每视频 3 张」|
| `FINE_DETECT_SIZE` | 640 | P2 | 小脸升级重检 |
| `FINE_MIN_FACE_RATIO` | 0.05 | P2 | 脸高小于画面高的 5% → 升级 |
| `FINE_JPEG_QUALITY` | 95 | P2 | 出图用的 JPEG 质量 |
| `FINE_UNSTABLE_THRESHOLD` / `_PENALTY` | 0.20 / 0.10 | 补充 | 邻域稳定性（溶帧）|
| `FACE_CUT_MARGIN_FRAC` / `FACE_CUT_PENALTY` | 0.01 / 0.15 | 补充 | 脸被画面边缘截断 |
| `HEADROOM_MAX` / `HEADROOM_PENALTY` | 0.12 / 0.05 | 补充 | 头顶留白过多 |
| `BLACKBAR_DETECT` | `cropdetect=24:2:0` | P3 | ⚠️ 不能用默认的 `round=16`（会把 640×360 报成 640×352）|
| `BLACKBAR_PROBE_FRAMES` | 200 | P3 | |
| `BLACKBAR_MIN_RATIO` | 0.40 | P3 | 检出来的区域太小 → 当没有黑边 |
| `HDR_TRANSFERS` | `('smpte2084', 'arib-std-b67')` | P3 | PQ / HLG |

---

## 7. 回归红线（改了会出事的地方）

| 红线 | 说明 |
|---|---|
| `import video_poster` 不装 OpenCV 也能成功 | 惰性 import 不能破 |
| 子进程一律带 `**no_window_kwargs()` | Windows 黑框 |
| `-vf fps=N:round=up` 不能改回默认 | 帧对齐 |
| 输出扩展名 ↔ 编码器必须一致 | `.jpg` ↔ mjpeg |
| 「停止」在分析途中生效 | `cancel_event` 每 32 帧查 |
| 采样只抽视频中间 70% | `SAMPLE_WINDOW` |
| 峰值内存不随视频长度增长 | 流式读管道 |
