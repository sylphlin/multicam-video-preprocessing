# Multi-Camera Video Pipeline & AI Editing Suite

[![Google GenAI SDK](https://img.shields.io/badge/Google%20GenAI%20SDK-v2.0+-4285F4.svg)](https://github.com/googleapis/python-genai)
[![Gemini 4 Hydrogen](https://img.shields.io/badge/Gemini%204-Hydrogen-yellow.svg)](https://cloud.google.com/vertex-ai)
[![FFmpeg](https://img.shields.io/badge/FFmpeg-EBU%20R128-red.svg)](https://ffmpeg.org/)

[English (en)](README.md) | [繁體中文 (zh-TW)](README.zh-TW.md) | [简体中文 (zh-CN)](README.zh-CN.md) | [日本語 (ja)](README.ja.md) | [한국어 (ko)](README.ko.md)

---

> [!IMPORTANT]
> **Google Antigravity 原生技能与工作流套件**  
> 本工具集提供适用于 **Google Antigravity**（采用 **Vertex AI Gemini 4 Hydrogen**，`gemini-4-hydrogen`）与专业非线性剪辑软件（**DaVinci Resolve**、**Adobe Premiere Pro**、**Final Cut Pro**）的三阶段多机位预处理与 AI 粗剪工作流。

---

**Multi-Camera Video Pipeline & AI Editing Suite** 执行 2 至 6 机位音频对齐、广播级响度标准化、AI 粗剪时间线生成与多机位预览视频渲染。在 Antigravity 对话窗口输入自然语言指令，Agent 即自动执行完整多机位工作流。

---

## 安装与 Google Cloud 环境配置 (`setup.sh`)

本项目遵循 [Agent Plugins 1.0](https://agent-plugins.org/) 规范，基于 **Google Cloud Vertex AI (ADC)** 与 **Cloud Storage (GCS)** 运行，无需 API Key。

### 步骤 1 — 安装 Antigravity Plugin

```bash
agy plugin install https://github.com/sylphlin/multicam-video-preprocessing
```

### 步骤 2 — 安装 Python 与音视频依赖

安装 `requirements.txt`。当系统未安装 FFmpeg 时，`static-ffmpeg` 会自动提供跨平台 `ffmpeg` 与 `ffprobe` 二进制文件；若系统已安装原生 FFmpeg，则优先保留原生环境与硬件加速（`h264_videotoolbox`）。

```bash
pip install -r ~/.gemini/config/plugins/multicam-video-preprocessing/requirements.txt
```

### 步骤 3 — 授权 ADC 并配置 Google Cloud 资源 (`setup.sh`)

授权 Application Default Credentials 并运行 `setup.sh`，自动创建 GCS 存储桶、双层生命周期规则（`raw/`: 2 天；交付物: 15 天）、IAM 权限与 `.env`：

```bash
gcloud auth application-default login
cd ~/.gemini/config/plugins/multicam-video-preprocessing
chmod +x setup.sh
./setup.sh --project YOUR_GCP_PROJECT_ID
```

### 项目目录结构（Agent Plugins 1.0 标准规范）
```text
multicam-video-preprocessing/
├── plugin.json                                           # Antigravity 插件清单文件
├── assets/
│   └── logo.svg                                          # 插件矢量图标
├── requirements.txt                                      # Python 与跨平台 static-ffmpeg 依赖清单
├── rules/
│   └── AGENTS.md                                         # 随 Plugin 打包的客户端执行期守则（只读、直接调用 CLI 与 Fail-Fast）
├── .agents/
│   └── rules/
│       └── DEVELOPMENT.md                                # 工作区与开发工程规范（Part I 执行守则 & Part II 开发规范）
├── skills/
│   └── multicam-video-preprocessing/                     # 标准技能包主干（Single Source of Truth）
│       ├── SKILL.md                                      # 技能规范与三阶段自动化执行手册
│       ├── scripts/                                      # 核心执行脚本与模块实体目录 (SSOT)
│       │   ├── multicam_pipeline.py                      # Stage 1: MFCC 同步、-14 LUFS 响度标准化、同步母带、网格合成
│       │   ├── generate_edl.py                           # Stage 2: Vertex AI Gemini 4 Hydrogen 多模态粗剪与智能静音分段
│       │   ├── export_fcp7_xml.py                        # Stage 3A: FCP7 XML 时间线导出（主要路径）
│       │   ├── edl_to_video.py                           # Stage 3B: 单次硬件加速视频渲染（次要路径）
│       │   └── modules/                                  # 声学、视频、静音分段、验证器与 GCP/Vertex AI 模块
│       └── assets/                                       # 提示词规范实体目录 (SSOT)
│           └── edl_interview_template.md                 # Gemini 多模态访谈粗剪规则
├── setup.sh                                              # 原生 gcloud 云端环境一键配置脚本
├── .env.example                                          # Vertex AI (ADC) 与 GCS 环境变量模板
└── tests/                                                # 离线单元测试套件 (54 项测试)
```

---

## 三阶段端到端工作流架构

```mermaid
flowchart TD
    classDef inputStyle fill:#2D3748,stroke:#4A5568,stroke-width:2px,color:#fff;
    classDef stage1Style fill:#2B6CB0,stroke:#2C5282,stroke-width:2px,color:#fff;
    classDef stage2Style fill:#319795,stroke:#285E61,stroke-width:2px,color:#fff;
    classDef stage3Style fill:#6B46C1,stroke:#553C9A,stroke-width:2px,color:#fff;
    classDef artifactStyle fill:#D69E2E,stroke:#B7791F,stroke-width:2px,color:#fff;
    classDef outputStyle fill:#276749,stroke:#1C4532,stroke-width:2px,color:#fff;

    subgraph Inputs["输入多机位素材"]
        A["原始多机位视频 (CAM1, CAM2 .. CAM6)<br/>(本地文件或 Google Drive 文件夹)"]:::inputStyle
    end

    subgraph S1["Stage 1: 多机位预处理与声学同步"]
        S1_1["1.1 MFCC 声学对齐与亚帧微调 (<0.125 ms)"]:::stage1Style
        S1_2["1.2 EBU R128 双阶段响度标准化 (-14 LUFS)"]:::stage1Style
        S1_3["交付成果 / 母带: 完整同步母带<br/>(CAM1_synced.mp4 .. CAMn_synced.mp4)"]:::outputStyle
        S1_4["中间产物: 多机合一全长网格视频<br/>(multicam_merged_full.mp4, 10 fps / 1s GOP)"]:::artifactStyle
        S1_1 --> S1_2
        S1_2 --> S1_3
        S1_3 --> S1_4
    end

    subgraph S2["Stage 2: Gemini 4 Hydrogen 多模态视频粗剪"]
        S2_1["2.1 静音感知智能分段 (30-40 分钟) 与并行推理<br/>(gemini-4-hydrogen, 1M Context / 65,536 Max Output, MEDIA_RESOLUTION_LOW + 动态 Thinking Level)"]:::stage2Style
        S2_2["2.2 8 项确定性 EDL 语义验证<br/>(6 项 ERROR + 2 项 WARN 检查)"]:::stage2Style
        EDL["中间产物: 统一剪辑决策表与验证报告<br/>(edl_full.csv + edl_full_report.md)"]:::artifactStyle
        S2_1 --> S2_2
        S2_2 --> EDL
    end

    subgraph S3A["Stage 3A (主要路径 90%): 专业 NLE 时间线"]
        S3A_ACT["3A. 导出 FCP7 XML 时间线<br/>(1:1 同步母带链接 & NTSC / Drop-Frame)"]:::stage3Style
        XML["交付成果: final_cut_full.xml<br/>(导入 DaVinci Resolve / Premiere Pro / Final Cut Pro)"]:::outputStyle
        S3A_ACT --> XML
    end

    subgraph S3B["Stage 3B (次要路径 10%): 直接渲染视频"]
        S3B_ACT["3B. 单次硬件加速视频渲染<br/>(VideoToolbox / libx264)"]:::stage3Style
        MP4["交付成果: final_cut_full.mp4<br/>(完整多机位粗剪视频)"]:::outputStyle
        S3B_ACT --> MP4
    end

    A --> S1_1
    S1_4 --> S2_1
    S1_3 --> S3A_ACT
    EDL --> S3A_ACT
    S1_3 --> S3B_ACT
    EDL --> S3B_ACT
```

---

## Antigravity 操作方式与使用场景 (Usage & Scenarios)

在 Antigravity 中提供两种调用方式：
1. **极简指令（`/skill` + `@文件`）**：选择 `/multicam-video-preprocessing`，并以 `@` 指定多机位视频文件或云端文件夹链接。
2. **自然语言指令**：直接描述多机位同步与剪辑需求，并附上 `@` 文件或云端链接。

### 场景 1：导出专业 NLE XML 时间线（推荐主要工作流）
- **适用场景**：将 AI 多机位粗剪决策导入 DaVinci Resolve、Adobe Premiere Pro 或 Final Cut Pro 进行精剪与调色。
- **方式 A（`/ + @` 极简指令）**：
  ```text
  /multicam-video-preprocessing 机位1: @CAM1.mp4, 机位2: @CAM2.mp4
  ```
- **方式 B（自然语言指令）**：
  ```text
  帮我同步 @CAM1.mp4 和 @CAM2.mp4，将响度标准化到 -14 LUFS，并导出可导入 DaVinci Resolve 的 FCP7 XML 粗剪时间线。
  ```
- **交付成果**：
  1. `final_cut_full.xml`（包含机位切换切点与剪辑理由标记的时间线）。
  2. `CAM1_synced.mp4`、`CAM2_synced.mp4`（完成时间对齐与 `-14 LUFS` 响度标准化的同步母带）。
- **导入 DaVinci Resolve 步骤**：
  1. 打开 DaVinci Resolve 并创建新项目。
  2. 将 `output/CAM1_synced.mp4` 与 `output/CAM2_synced.mp4` 拖入 **Media Pool**。
  3. 选择 **File -> Import -> Timeline...**（`Cmd + Shift + I`）并导入 `final_cut_full.xml`。

### 场景 2：直接渲染多机位粗剪成品视频
- **适用场景**：无需打开剪辑软件，直接输出完成机位切换的 MP4 粗剪视频。
- **方式 A（`/ + @` 极简指令）**：
  ```text
  /multicam-video-preprocessing 机位1: @CAM1.mp4, 机位2: @CAM2.mp4, 输出: 直接渲染 MP4
  ```
- **方式 B（自然语言指令）**：
  ```text
  帮我把 @CAM1.mp4 和 @CAM2.mp4 做多机位 AI 粗剪，并直接渲染生成 final_cut_full.mp4。
  ```
- **交付成果**：
  1. `final_cut_full.mp4`（单次硬件加速渲染的完整视频）。
  2. `edl_full.csv` 与 `edl_full_report.md`（机位切换决策表与 8 项语义验证报告）。

### 场景 3：从 Google Drive 文件夹执行多机位同步与粗剪
- **适用场景**：处理共享 Google Drive 文件夹内的所有机位文件，并自动执行 `md5Checksum` 缓存校验。
- **方式 A（`/ + @` 极简指令）**：
  ```text
  /multicam-video-preprocessing 文件夹: https://drive.google.com/drive/folders/FOLDER_ID
  ```
- **方式 B（自然语言指令）**：
  ```text
  从这个 Google Drive 文件夹 https://drive.google.com/drive/folders/FOLDER_ID 下载多机位视频，完成音频同步与 -14 LUFS 标准化，并导出 FCP7 XML 时间线。
  ```
- **交付成果**：
  1. `CAM1_synced.mp4` .. `CAMn_synced.mp4`（同步与响度标准化母带）。
  2. `edl_full.csv`、`edl_full_report.md` 与 `final_cut_full.xml`。

---

## 三阶段核心技术说明

### Stage 1：多机位同步与预处理
1. **MFCC 声学时间对齐与亚帧微调（`<0.125 ms`）**：执行三阶扫描（120 秒快速扫描 $\rightarrow$ 全长 MFCC $\rightarrow$ 原始波形 1D FFT），将对齐精度锁定至 `8 kHz` 单一音频采样点，并降低 `97.7%` FFT 内存占用。
2. **EBU R128 (`-14 LUFS`) 双阶段线性响度标准化**：第一阶段测量 `I`、`LRA = 11.0 LU` 与 `TP = -1.5 dBTP`；第二阶段应用线性增益（`linear=true`），消除动态压缩呼吸效应。
3. **逐帧同步母带导出 (`CAM*_synced.mp4`)**：默认采用硬件加速重编码（`h264_videotoolbox` 或 `libx264`，`20 Mbps`），防止关键帧偏移。
4. **全长轻量网格合成 (`multicam_merged_full.mp4`)**：将 2 至 6 机位合成为单一标记画布（$\le 1920 \times 1080$，每格 $\ge 640 \times 480$），采用 `10 fps`、`1.2 Mbps` 与 1 秒短 GOP 编码。

### Stage 2：Gemini 4 Hydrogen 多模态粗剪决策、双人分割与静音感知智能分段
1. **片头倒计时与场记板剔除**：移除场记板、试音与开拍倒计时（`5, 4, 3, 2, 1`），验证 `[Global_Start_Time, Global_Start_Time + 2.0s]` 确保零倒计时残留，并在 `Global_End_Time` 裁除收工闲聊。
2. **Gemini 4 Hydrogen 标准多模态推理**：
   - 默认采用模型 `gemini-4-hydrogen`（**Vertex AI Gemini 4 Hydrogen**），提供统一 `1M` Token 上下文窗口，并对思考与输出 Token 共享 `65,536` `max_output_tokens` 上限。
   - 运行标准多模态模式（`MEDIA_RESOLUTION_LOW`），通过 `resolve_thinking_level` 按视频时长动态映射 `thinking_level`（`low` / `medium` / `high`），并省略 `temperature` 参数以兼容 Gemini 4。
3. **静音感知智能分段（`30–40 分钟` 窗口）**：
   - 40 分钟（`2400s`）以内的视频以单次推理完成。
   - 超过 40 分钟的视频由 `generate_edl.py` 通过 `ffmpeg silencedetect` 与 RMS 能量波谷检测自然语音停顿点，无损切分至 `<output_dir>/_edl_chunks/`。
   - 系统将分段并行上传至 `gs://<bucket>/raw/edl_chunks/` 执行推理，平移时间码并拼接为单一 `edl_full.csv`，最后在 `finally` 块中删除本地与 GCS 临时分段。
4. **双人左右分割与自动人物构图/视线校准 (`SPLIT:LEFT+RIGHT`)**：
   - 通过高解析关键帧与既有 Vertex AI Gemini 结构化 JSON（零新增本地 CV 依赖），自动生成 `camera_framing.json`（人物水平中心 `subject_center_x`、视线朝向与景别）。
   - 访谈模板在双人实质重叠发话（`>= 2.5s`）或高频来回交锋时，优先切换实体双人全景，若无则输出 `SPLIT:LEFT+RIGHT` 并自动确保相反朝向呈面对面排列（同向不翻转，1 至 2 秒简短附和仍不切镜）。
5. **8 项确定性 EDL 语义验证**：验证 `E_NO_ROWS`、`E_PARSE_TIME`、`E_NEGATIVE_DURATION`、`E_NON_MONOTONIC`、`E_OVERLAP`、`E_EMPTY_CAMERA`、`W_UNKNOWN_CAMERA` 与 `W_GAP`（支持单机位与 `SPLIT:` 复合语法），并输出 `edl_full.csv` 与 `edl_full_report.md`。

### Stage 3A & 3B：导出 FCP7 XML 时间线与硬件加速渲染
- **Stage 3A（主要路径）**：直接链接同步母带（或通过 `--use-raw-media` 链接原始文件）并建立 1:1 时间码映射（`start == in`, `end == out`），支持 NTSC 分数帧率（`23.976`, `29.97`, `59.94`）与丢帧时间码（Drop-Frame）；遇 `SPLIT:` 输出原生双轨 `V1+V2` 搭配 `Basic Motion` + `Crop` 滤镜（适配 DaVinci Resolve 与 Premiere Pro），支持 `--split-style crop|fit`、`--split-gap 4`、`--camera-crop-x`。
- **Stage 3B（次要路径）**：按需由同步母带执行硬件加速渲染输出 `final_cut_full.mp4`，对 `SPLIT:` 区间以 FFmpeg 按需合成并与 Stage 3A 共用同一构图与分隔线几何。

---

## GCS 双层生命周期规则 (`gs://multicam-video-${PROJECT_ID}`)

| GCS 路径前缀 (`matchesPrefix`) | 存储对象 | 保留天数 (`age`) | 清理机制 |
| :--- | :--- | :--- | :--- |
| **`raw/`** | 暂存网格视频 (`multicam_merged_full.mp4`) 与分段档 (`raw/edl_chunks/*`) | **2 天 (`age: 2`)** | `raw/edl_chunks/*` 在推理结束后立即由 `finally` 删除；全长文件保留 2 天供 SHA-256 缓存复用，期满自动删除。 |
| **`output/`**、**`deliverables/`**、**`multicam_assets/`** | XML/CSV 时间线、渲染视频与验证报告 | **15 天 (`age: 15`)** | 保留 15 天供团队审阅，期满自动清理。 |

---

## 许可证 (License)

本项目采用 [MIT License](LICENSE) 授权。
