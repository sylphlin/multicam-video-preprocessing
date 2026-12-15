# Multi-Camera Video Pipeline & AI Editing Suite

[![Google GenAI SDK](https://img.shields.io/badge/Google%20GenAI%20SDK-v2.0+-4285F4.svg)](https://github.com/googleapis/python-genai)
[![Gemini 4 Hydrogen](https://img.shields.io/badge/Gemini%204-Hydrogen-yellow.svg)](https://cloud.google.com/vertex-ai)
[![FFmpeg](https://img.shields.io/badge/FFmpeg-EBU%20R128-red.svg)](https://ffmpeg.org/)

[English (en)](README.md) | [繁體中文 (zh-TW)](README.zh-TW.md) | [简体中文 (zh-CN)](README.zh-CN.md) | [日本語 (ja)](README.ja.md) | [한국어 (ko)](README.ko.md)

---

> [!IMPORTANT]
> **Google Antigravity 原生技能與工作流套件**  
> 本工具組提供適用於 **Google Antigravity**（採用 **Vertex AI Gemini 4 Hydrogen**，`gemini-4-hydrogen`）與專業非線性剪輯軟體（**DaVinci Resolve**、**Adobe Premiere Pro**、**Final Cut Pro**）的三階段多機位前處理與 AI 粗剪工作流。

---

**Multi-Camera Video Pipeline & AI Editing Suite** 執行 2 至 6 機位音訊同步、廣播級響度標準化、AI 粗剪時間軸生成與多機位預覽影片渲染。於 Antigravity 對話視窗輸入自然語言指令，Agent 即自動執行完整多機位工作流。

---

## 安裝與 Google Cloud 環境設定 (`setup.sh`)

本專案符合 [Agent Plugins 1.0](https://agent-plugins.org/) 規範，基於 **Google Cloud Vertex AI (ADC)** 與 **Cloud Storage (GCS)** 運作，免除管理 API Key。

### 步驟 1 — 安裝 Antigravity Plugin

```bash
agy plugin install https://github.com/sylphlin/multicam-video-preprocessing
```

### 步驟 2 — 安裝 Python 與影音相依套件

安裝 `requirements.txt`。當系統未安裝 FFmpeg 時，`static-ffmpeg` 會自動提供跨平台 `ffmpeg` 與 `ffprobe` 執行檔；若系統已安裝原生 FFmpeg，則優先保留原生環境與硬體加速（`h264_videotoolbox`）。

```bash
pip install -r ~/.gemini/config/plugins/multicam-video-preprocessing/requirements.txt
```

### 步驟 3 — 授權 ADC 並配置 Google Cloud 資源 (`setup.sh`)

授權 Application Default Credentials 並執行 `setup.sh`，自動建立 GCS 儲存桶、雙層生命週期規則（`raw/`: 2 天；交付產物: 15 天）、IAM 權限與 `.env`：

```bash
gcloud auth application-default login
cd ~/.gemini/config/plugins/multicam-video-preprocessing
chmod +x setup.sh
./setup.sh --project YOUR_GCP_PROJECT_ID
```

### 專案目錄結構（Agent Plugins 1.0 標準規範）
```text
multicam-video-preprocessing/
├── plugin.json                                           # Antigravity 外掛宣告清單
├── assets/
│   └── logo.svg                                          # 外掛向量圖示
├── requirements.txt                                      # Python 與跨平台 static-ffmpeg 相依套件清單
├── rules/
│   └── AGENTS.md                                         # 打包於 Plugin 內的客戶端執行期守則（唯讀、直接呼叫 CLI 與 Fail-Fast）
├── .agents/
│   └── rules/
│       └── DEVELOPMENT.md                                # 工作區與開發工程規範（Part I 執行守則 & Part II 開發規範）
├── skills/
│   └── multicam-video-preprocessing/                     # 標準技能套件主幹（Single Source of Truth）
│       ├── SKILL.md                                      # 技能規範與三階段自動化執行手冊
│       ├── scripts/                                      # 核心執行腳本與模組實體目錄 (SSOT)
│       │   ├── multicam_pipeline.py                      # Stage 1: MFCC 同步、-14 LUFS 響度標準化、同步母帶、網格合成
│       │   ├── generate_edl.py                           # Stage 2: 人物構圖校準、Vertex AI Gemini 4 Hydrogen 多模態粗剪與智慧靜音分段
│       │   ├── export_fcp7_xml.py                        # Stage 3A: FCP7 XML 時間軸匯出，支援原生 V1+V2 分割畫面（主要路徑）
│       │   ├── edl_to_video.py                           # Stage 3B: 硬體加速影片渲染與按需分割合成（次要路徑）
│       │   └── modules/                                  # 聲學、視訊、人物定位、複合排版、靜音分段、驗證器與 GCP/Vertex AI 模組
│       └── assets/                                       # 提示詞規範實體目錄 (SSOT)
│           └── edl_interview_template.md                 # Gemini 多模態訪談粗剪與雙人分割規則
├── setup.sh                                              # 原生 gcloud 雲端環境一鍵配置腳本
├── .env.example                                          # Vertex AI (ADC) 與 GCS 環境變數範本
└── tests/                                                # 離線單元測試套件 (69 項測試)
```

---

## 三階段端到端工作流架構

```mermaid
flowchart TD
    classDef inputStyle fill:#2D3748,stroke:#4A5568,stroke-width:2px,color:#fff;
    classDef stage1Style fill:#2B6CB0,stroke:#2C5282,stroke-width:2px,color:#fff;
    classDef stage2Style fill:#319795,stroke:#285E61,stroke-width:2px,color:#fff;
    classDef stage3Style fill:#6B46C1,stroke:#553C9A,stroke-width:2px,color:#fff;
    classDef artifactStyle fill:#D69E2E,stroke:#B7791F,stroke-width:2px,color:#fff;
    classDef outputStyle fill:#276749,stroke:#1C4532,stroke-width:2px,color:#fff;

    subgraph Inputs["輸入多機位素材"]
        A["原始多機位影片 (CAM1, CAM2 .. CAM6)<br/>(本機檔案或 Google Drive 資料夾)"]:::inputStyle
    end

    subgraph S1["Stage 1: 多機位前處理與聲學同步"]
        S1_1["1.1 MFCC 聲學對齊與次影格微調 (<0.125 ms)"]:::stage1Style
        S1_2["1.2 EBU R128 雙階段響度標準化 (-14 LUFS)"]:::stage1Style
        S1_3["交付成果 / 母帶: 完整同步母帶<br/>(CAM1_synced.mp4 .. CAMn_synced.mp4)"]:::outputStyle
        S1_4["中繼產物: 多機合一完整網格影片<br/>(multicam_merged_full.mp4, 10 fps / 1s GOP)"]:::artifactStyle
        S1_1 --> S1_2
        S1_2 --> S1_3
        S1_3 --> S1_4
    end

    subgraph S2["Stage 2: Gemini 4 Hydrogen 多模態影片粗剪"]
        S2_1["2.1 靜音感知智慧分段 (30-40 分鐘) 與平行推論<br/>(gemini-4-hydrogen, 1M Context / 65,536 Max Output, MEDIA_RESOLUTION_LOW + 動態 Thinking Level)"]:::stage2Style
        S2_2["2.2 8 項確定性 EDL 語意驗證<br/>(6 項 ERROR + 2 項 WARN 檢查)"]:::stage2Style
        EDL["中繼產物: 統一剪輯決策表與驗證報告<br/>(edl_full.csv + edl_full_report.md)"]:::artifactStyle
        S2_1 --> S2_2
        S2_2 --> EDL
    end

    subgraph S3A["Stage 3A (主要路徑 90%): 專業 NLE 時間軸"]
        S3A_ACT["3A. 匯出 FCP7 XML 時間軸<br/>(1:1 同步母帶連結 & NTSC / Drop-Frame)"]:::stage3Style
        XML["交付成果: final_cut_full.xml<br/>(匯入 DaVinci Resolve / Premiere Pro / Final Cut Pro)"]:::outputStyle
        S3A_ACT --> XML
    end

    subgraph S3B["Stage 3B (次要路徑 10%): 直接渲染影片"]
        S3B_ACT["3B. 單次硬體加速影片渲染<br/>(VideoToolbox / libx264)"]:::stage3Style
        MP4["交付成果: final_cut_full.mp4<br/>(完整多機位粗剪影片)"]:::outputStyle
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

## Antigravity 操作方式與使用情境 (Usage & Scenarios)

在 Antigravity 中提供兩種呼叫方式：
1. **極簡指令（`/skill` + `@檔案`）**：選擇 `/multicam-video-preprocessing`，並以 `@` 指定多機位影片檔案或雲端資料夾連結。
2. **自然語言指令**：直接描述多機位同步與剪輯需求，並附上 `@` 檔案或雲端連結。

### 情境 1：匯出專業 NLE XML 時間軸（建議主要工作流）
- **適用場景**：將 AI 多機位粗剪決策匯入 DaVinci Resolve、Adobe Premiere Pro 或 Final Cut Pro 進行精剪與調色。
- **方式 A（`/ + @` 極簡指令）**：
  ```text
  /multicam-video-preprocessing 機位1: @CAM1.mp4, 機位2: @CAM2.mp4
  ```
- **方式 B（自然語言指令）**：
  ```text
  幫我同步 @CAM1.mp4 與 @CAM2.mp4，將響度標準化至 -14 LUFS，並產生可匯入 DaVinci Resolve 的 FCP7 XML 粗剪時間軸。
  ```
- **交付成果**：
  1. `final_cut_full.xml`（包含機位切換切點與剪輯理由標記的時間軸）。
  2. `CAM1_synced.mp4`、`CAM2_synced.mp4`（完成時間對齊與 `-14 LUFS` 響度標準化的同步母帶）。
- **匯入 DaVinci Resolve 步驟**：
  1. 開啟 DaVinci Resolve 並建立新專案。
  2. 將 `output/CAM1_synced.mp4` 與 `output/CAM2_synced.mp4` 拖入 **Media Pool**。
  3. 點選 **File -> Import -> Timeline...**（`Cmd + Shift + I`）並選擇 `final_cut_full.xml`。

### 情境 2：直接渲染多機位粗剪成品影片
- **適用場景**：不開啟剪輯軟體，直接輸出完成機位切換的 MP4 粗剪影片。
- **方式 A（`/ + @` 極簡指令）**：
  ```text
  /multicam-video-preprocessing 機位1: @CAM1.mp4, 機位2: @CAM2.mp4, 輸出: 直接渲染 MP4
  ```
- **方式 B（自然語言指令）**：
  ```text
  幫我把 @CAM1.mp4 和 @CAM2.mp4 做多機位 AI 粗剪，並直接渲染出 final_cut_full.mp4。
  ```
- **交付成果**：
  1. `final_cut_full.mp4`（單次硬體加速渲染之完整影片）。
  2. `edl_full.csv` 與 `edl_full_report.md`（機位切換決策表與 8 項語意驗證報告）。

### 情境 3：從 Google Drive 資料夾執行多機位同步與粗剪
- **適用場景**：處理共用 Google Drive 資料夾內的所有機位檔案，並自動執行 `md5Checksum` 快取驗證。
- **方式 A（`/ + @` 極簡指令）**：
  ```text
  /multicam-video-preprocessing 資料夾: https://drive.google.com/drive/folders/FOLDER_ID
  ```
- **方式 B（自然語言指令）**：
  ```text
  從這個 Google Drive 資料夾 https://drive.google.com/drive/folders/FOLDER_ID 下載多機位素材，完成音訊同步與 -14 LUFS 標準化，並匯出 FCP7 XML 時間軸。
  ```
- **交付成果**：
  1. `CAM1_synced.mp4` .. `CAMn_synced.mp4`（同步與響度標準化母帶）。
  2. `edl_full.csv`、`edl_full_report.md` 與 `final_cut_full.xml`。

---

## 三階段核心技術說明

### Stage 1：多機位同步與前處理
1. **MFCC 聲學時間對齊與次影格微調（`<0.125 ms`）**：執行三階掃描（120 秒快速掃描 $\rightarrow$ 全長 MFCC $\rightarrow$ 原始波形 1D FFT），將對齊誤差鎖定於 `8 kHz` 單一音訊取樣點內，並降低 `97.7%` FFT 記憶體佔用。
2. **EBU R128 (`-14 LUFS`) 雙階段線性響度標準化**：第一階段測量 `I`、`LRA = 11.0 LU` 與 `TP = -1.5 dBTP`；第二階段套用線性增益（`linear=true`），避免動態壓縮失真。
3. **逐幀同步母帶匯出 (`CAM*_synced.mp4`)**：預設以硬體加速重編碼（`h264_videotoolbox` 或 `libx264`，`20 Mbps`），消除關鍵影格偏移。
4. **全長輕量網格合成 (`multicam_merged_full.mp4`)**：將 2 至 6 機位合成為單一標記畫布（$\le 1920 \times 1080$，每格 $\ge 640 \times 480$），採用 `10 fps`、`1.2 Mbps` 與 1 秒短 GOP 編碼。

### Stage 2：Gemini 4 Hydrogen 多模態粗剪決策與靜音感知智慧分段
1. **片頭倒數與場記板剔除**：移除場記板、試音與開拍倒數（`5, 4, 3, 2, 1`），驗證 `[Global_Start_Time, Global_Start_Time + 2.0s]` 確保零倒數殘留，並於 `Global_End_Time` 裁除收工閒聊。
2. **Gemini 4 Hydrogen 標準多模態推論**：
   - 預設採用模型 `gemini-4-hydrogen`（**Vertex AI Gemini 4 Hydrogen**），提供統一 `1M` Token 上下文視窗，並對思考與輸出 Token 共用 `65,536` `max_output_tokens` 上限。
   - 執行標準多模態模式（`MEDIA_RESOLUTION_LOW`），透過 `resolve_thinking_level` 依影片長度動態映射 `thinking_level`（`low` / `medium` / `high`），並省略 `temperature` 參數以相容 Gemini 4。
3. **靜音感知智慧分段（`30–40 分鐘` 視窗）**：
   - 40 分鐘（`2400s`）以內的影片以單次推論完成。
   - 超過 40 分鐘的影片由 `generate_edl.py` 透過 `ffmpeg silencedetect` 與 RMS 能量波谷偵測自然語音停頓點，無損切分至 `<output_dir>/_edl_chunks/`。
   - 系統將分段平行上傳至 `gs://<bucket>/raw/edl_chunks/` 執行推論，平移時間碼並縫合為單一 `edl_full.csv`，最後於 `finally` 區塊刪除本機與 GCS 暫存分段。
4. **雙人左右分割與自動人物構圖/視線校準 (`SPLIT:LEFT+RIGHT`)**：
   - 透過高解析關鍵影格與既有 Vertex AI Gemini 結構化 JSON（零新增本機 CV 套件），自動產出 `camera_framing.json`（記錄每支機位的 `subject_center_x`、`facing_direction` 與 `shot_type`）。
   - 訪談樣板遇到雙人實質重疊發話（`>= 2.5s`）或高頻密集來回交鋒時，若現場有涵蓋該兩人的實體雙人全景則優先切實體全景，否則輸出 `SPLIT:LEFT+RIGHT`（仍過濾 1 至 2 秒簡短附和）。朝向相反時由程式確保面對面排列（`→ | ←`），同向或正面則不翻轉畫面。
5. **8 項確定性 EDL 語意驗證**：驗證 `E_NO_ROWS`、`E_PARSE_TIME`、`E_NEGATIVE_DURATION`、`E_NON_MONOTONIC`、`E_OVERLAP`、`E_EMPTY_CAMERA`、`W_UNKNOWN_CAMERA` 與 `W_GAP`（同時支援單機位與 `SPLIT:LEFT+RIGHT` 複合語法），並輸出 `edl_full.csv` 與 `edl_full_report.md`。

### Stage 3A & 3B：匯出 FCP7 XML 時間軸與硬體加速渲染
- **Stage 3A（主要路徑）**：直接連結同步母帶（或透過 `--use-raw-media` 連結原始檔）並建立 1:1 時間碼對應（`start == in`, `end == out`），支援 NTSC 分數影格率（`23.976`, `29.97`, `59.94`）與掉格時間碼（Drop-Frame）。遇 `SPLIT:LEFT+RIGHT` 時輸出原生雙軌 `V1 + V2` 搭配 FCP7 XML v4 `Basic Motion` + `Crop` 濾鏡（以 DaVinci Resolve 為主基準並相容 Premiere Pro），依人物中心點 `cx` 自動裁切並支援 `--split-style crop|fit`、`--split-gap 4`、`--camera-crop-x`。
- **Stage 3B（次要路徑）**：依需求由同步母帶執行硬體加速渲染輸出 `final_cut_full.mp4`，並對 `SPLIT:LEFT+RIGHT` 區間按需以 FFmpeg 套用與 Stage 3A 一致的構圖與分隔線幾何進行合成串接。

---

## GCS 雙層生命週期規則 (`gs://multicam-video-${PROJECT_ID}`)

| GCS 路徑前綴 (`matchesPrefix`) | 儲存內容 | 保留天數 (`age`) | 清理機制 |
| :--- | :--- | :--- | :--- |
| **`raw/`** | 暫存網格影片 (`multicam_merged_full.mp4`) 與分段檔 (`raw/edl_chunks/*`) | **2 天 (`age: 2`)** | `raw/edl_chunks/*` 於推論結束後立即由 `finally` 刪除；全長檔案保留 2 天供 SHA-256 快取重用，期滿自動刪除。 |
| **`output/`**、**`deliverables/`**、**`multicam_assets/`** | XML/CSV 時間軸、渲染成品與驗證報告 | **15 天 (`age: 15`)** | 保留 15 天供團隊下載與審閱，期滿自動清理。 |

---

## 授權條款 (License)

本專案採用 [MIT License](LICENSE) 授權。
