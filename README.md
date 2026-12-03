# 北大课程回放助手

在北大教学网录播播放器内搜索字幕、点击时间戳回听、逐句校对，并保存可回查的复习笔记。项目由 Chrome / Edge 扩展和本机 Python 服务组成。WhisperX 在本机转写，DeepSeek 校对和笔记是可选功能。

## 功能

| 用户操作 | 已实现的处理 |
|---|---|
| 打开教学网课程回放 | 在真实 `onlineroomse.pku.edu.cn/player` iframe 中显示“字幕 · 复习”按钮；列表页有提示 |
| 检测媒体 | 携带 `app_id`、课次 `auth_data`、Cookie 中 JWT 调用初始化接口，识别 MP4 / HLS |
| 获取音频 | MP4 全量或连续 Range 下载；已授权的 AES-128 HLS 分段下载、解密、合并；FFmpeg 提取 WAV |
| 生成中文字幕 | WhisperX 中文 ASR + 中文强制对齐，保留原视频秒数与字词时间；失败时明确标为句段时间 |
| 区分说话人 | 配置 HF_TOKEN 后运行 pyannote；无权限或运行失败时保留字幕并显示警告，不假装已分离 |
| 确认谁在说话 | 将 `SPEAKER_00` 等编号手动命名；也可新增标签并修改某句所属说话人 |
| 看字幕、定位 | 原生视频字幕轨；点字幕文字或时间跳转；搜索字幕 / 说话人；控制播放、暂停和倍速 |
| 编辑与保存 | 修改字幕文字、起止秒数、说话人；按课次保存在本机；版本冲突拒绝覆盖 |
| 校对字幕 | 选择片段，本机生成多个识别候选；可结合课程术语请 DeepSeek 给建议，逐句回听、接受、拒绝或恢复 |
| 用 DeepSeek 整理 | 显式同意发送文字及 API 费用后，分批生成摘要、章节、知识点、公式和复习问答 |
| 回查 AI 笔记 | 每个条目引用有效字幕 ID，按钮跳回原视频；修改字幕后旧笔记失效 |
| 导出 | JSON、SRT、VTT、TXT、Markdown 笔记、WAV 音频；支持本课 JSON 字幕回导 |

**“说话人分离”不自动知道真实姓名。** 同一编号只在本课次内代表一组声音；重叠发言、远处学生提问、麦克风切换都可能出错。

**“带小数秒时间戳”不等于测得毫秒级准确率。** 对齐模型无法对齐的数字、符号、专业术语会保留原句并标为待核对。公式来自字幕整理，本版不读取板书或课件图像；全部标记待核对，LaTeX 以文本显示。

## 安装与启动

准备 Python 3.11 或 3.12、Chrome 或 Edge，以及 PATH 中的 FFmpeg。可先运行 `python diagnose.py` 检查环境。

在项目目录执行以下 Windows PowerShell 命令。使用已有配置时保留现有的 `.env`。

```powershell
python -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements-asr.txt
if (-not (Test-Path -LiteralPath .env)) { Copy-Item -LiteralPath .env.example -Destination .env }
& .\.venv\Scripts\python.exe start_service.py
```

- 示例配置使用 CPU、`small` 模型和 int8。首次转写会下载模型。Windows 上已有兼容的 CUDA 版 PyTorch 时，可以改用 `run_windows_gpu.py` 启动。
- 需要说话人分离时，在 `.env` 填 `HF_TOKEN`，并使用同一 Hugging Face 账户接受模型协议。[pyannote community-1](https://huggingface.co/pyannote/speaker-diarization-community-1)
- 需要用 DeepSeek 校对或生成笔记时，在 `.env` 填 `DEEPSEEK_API_KEY`，可用 `DEEPSEEK_MODEL` 指定模型。每次请求前在播放器面板确认发送和计费。
- 在 Chrome 或 Edge 扩展管理页开启开发者模式，选择“加载已解压的扩展程序”，选中 `extension/`。
- 服务默认监听 `127.0.0.1:8765`。在扩展设置中填入服务终端显示的本机配对令牌并检查连接。登录北大教学网并打开课堂实录的“观看”页。若浏览器询问本地网络访问权限，允许扩展访问本机服务。

## 课程里的使用顺序

1. 从教学网录播列表点“观看”，在播放器右上角打开“字幕 · 复习”。
2. 点“检测媒体”。平台转写为空会明确显示；本版即使发现平台文字，也不自动猜测尚未验证的时间字段格式，仍使用本机 ASR。
3. 选择本课媒体，点“生成字幕 + 分离说话人”。首次使用会下载模型，整课下载与识别可能较久，服务窗口需保持运行。
4. 在“管理 / 导出”给说话人命名，必要时逐句改文本、时间、所属说话人，再点“保存修改”。也可以在“AI 校对”选一段回听并检查候选。
5. 在“AI 笔记”勾选同意，点“交给 DeepSeek 整理”。笔记生成后点击时间回到视频核对；点击后字幕列表也定位到对应页。
6. 导出 JSON 作可编辑备份，导出 MD 作复习笔记；SRT/VTT 可用于其他播放器。WAV 使用短时一次性本机链接下载。

重新 ASR 会替换原字幕和手动编辑，面板会提示先导出备份。导入 JSON 会先进入编辑区，需显式保存。导入的 AI 笔记不直接作为可信笔记写回。

## 数据保存在哪里

项目 `data` 目录保存课次 JSON、WAV 和本机配对令牌。课程文件名使用课程/课次键的散列，不含登录 URL。浏览器只保存配对令牌；原课视频与 HLS 密钥为临时文件 / 内存，结束后清理。课堂音频 WAV 会留在本机供导出。

教学网登录状态供扩展访问当前回放使用，资源 Cookie 由本机下载器临时使用。生成 AI 笔记会将字幕文字、字幕 ID 和说话人编号发给 DeepSeek。AI 校对还会发送候选文字、邻近字幕和你提供的课程术语。课堂文字本身可能包含个人信息，发送前请检查。

备份时保存自己的整个 `data` 目录；对外分享代码时排除 `data`、`.env`。保留 WAV 会占用磁盘：2 小时 16 kHz 单声道 16-bit 音频约 230 MB，处理时还需要存放原媒体与临时文件。

## 开发与测试

| 路径 | 用途 |
|---|---|
| `extension/` | 无构建步骤的 MV3 扩展 |
| `server/` | 本机 HTTP 服务、媒体下载、ASR、笔记、版本存储 |
| `diagnose.py` | 环境诊断 |
| `start_service.py` | 安装依赖后的服务启动入口 |
| `demo/sample-transcript.json` | 人工编写的字幕，可供浏览器交互测试使用 |
| `tests/` | Python、Node 和浏览器交互测试 |
| `docs/ARCHITECTURE.md` | 认证、时间轴、数据模型及适配边界 |
| `docs/REFINEMENT.md` | 字幕候选、校对和修订历史 |
| `EVALUATION.md` | 使用人工参考稿评估识别结果 |

```powershell
& .\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"
npm test
```

浏览器测试另需运行 `npm install` 和 `npx playwright install chromium`，再运行 `npm run test:ui`。默认使用模拟播放器和人工字幕。识别准确率需以真实音频和人工参考稿单独评估。

本项目只处理你有权访问并允许用于个人学习的课程回放，不提供访问控制绕过、批量扫描或对外传播功能。

## 许可证

项目源码采用 [MIT 许可证](LICENSE)。
