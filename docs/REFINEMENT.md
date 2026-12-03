# AI 校对 v0.2.0

## 已实现的流程

1. 使用本课已经保存的 `data/audio/<课次哈希>.wav` 和当前字幕，选择一个时间范围。一批最多 120 条，与区间相交的字幕会整条处理，不裁掉句头句尾。
2. 对每条不超过 28 秒的字幕读取原始音频区间。本机 faster-whisper / CTranslate2 返回最多四个真实 beam 候选及原始分数，另保留 c0 原文；与原文相同的候选会将声学分数合并到 c0。音频解码不注入术语或原稿。
3. 每八条有不同候选的字幕组成一批。DeepSeek 接收候选、分数、前后各一句的有限文字和用户输入的课程上下文。模型只可返回现有候选 ID 或 null，不允许提供自创替换文本、时间或说话人。
4. 校验响应完整性、重复 ID 和候选归属；否定词、条件、数字、英文、符号及大幅修改会加回听提示。
5. 卸载候选模型后，加载中文对齐模型，为建议文字重新计算时间。未覆盖全部字词时使用原句段时间，删除旧字词时间。时间对齐不是内容正确性的验证。
6. 完整批次以待确认建议保存，原字幕保持不变。用户接受后，替换同一字幕 ID 的文本和时间；保留说话人 ID 与手动名称，更新原生字幕轨道，并使旧 AI 笔记失效。
7. 拒绝保留现有字幕；恢复原稿会恢复该次修改前的内容。如果字幕已在其他页面或人工编辑中变化，拒绝旧建议覆盖新内容。

这是一条有明确输入输出的多模型工作流。第一版未训练新的声学模型、未让多个语言模型互相投票，也未接入第二个不同体系的 ASR。选择不同于初稿的候选模型可获得不同模型的识别结果；只选同一个 small 时，提供的是同一模型的多条解码路径。

## 配置与资源

- 原有 `.venv`、Torch CUDA、FFmpeg、WhisperX 和 GPU 启动器继续使用；升级器不运行 pip、不覆盖 `.env`。
- 默认候选模型 small，复用原模型缓存；medium/large-v3 可在界面选择，首次使用需要下载，显存与速度需实机验证。
- `ASR_DEVICE` / `ASR_COMPUTE_TYPE` 控制候选解码，`HF_HUB_CACHE` 沿用 GPU 启动器的 `.models/huggingface/hub`。
- `DEEPSEEK_API_KEY` 与可选 `DEEPSEEK_MODEL` 从本机环境读取，默认 API 模型 `deepseek-flash`。API 端点固定为 `https://api.deepseek.com/chat/completions`。
- 说话人分离仍使用现有 WhisperX / pyannote 流程。若未配置 `HF_TOKEN` 或未取得模型访问权限，AI 校对不会补出说话人身份。不同课次的 A/B 编号不表示同一个人。

## 数据与历史

JSON 的 `schema_version` 升为 2，旧字幕仍可载入。`segments` 始终是实际播放和导出的字幕；`refinements` 是校对批次数组，每批有原稿、候选、选择、建议、理由、风险、处理状态。SRT/VTT/TXT 不会混入待确认建议；JSON 与 Markdown 可保留修改记录。

每份文档最多 20 批历史。AI 校对中的“归档已处理记录”先把完整当前文档保存到 `data/review-archives`，再移除不含待确认建议的批次；待处理批次保留。归档不改变字幕，也不使笔记失效。需要恢复归档时，可在管理/导出页导入该 JSON 备份；导入会恢复整份文档，先备份当前编辑。

请求 DeepSeek 不发送音频、Cookie、JWT、课次授权、媒体 URL、配对令牌或手动说话人姓名。用户主动填写在课程上下文中的文字会发送。候选和理由以文本显示，不作为 HTML 或代码执行。

所有模型与 API 测试均应使用有权处理的音频。请求没有自动付费重试；已发送的请求可能在超时或取消后计费，只有整批成功才保存建议。

## 已知边界

- 这一版只在候选中选择，正确文字不在候选里时无法凭空补出；支持选择“无法确定”。未发现不同候选也不等于原文正确。
- 当前按字幕区间复核，初稿漏掉整段话时没有可复核的字幕条目；需要重新 ASR，或先手动补充时间范围。错误的原始切段也会影响候选。
- 远处学生提问、同声重叠、音质差和公式口述仍可能出错。声学分数不是校准后的准确概率。
- 所有修改默认待确认，不自动采纳。接受和恢复都会保存到本机。
- 缓存音频需要与当前课次对应。新版重新 ASR 只有成功且版本检查通过才替换缓存音频；保存失败会回滚音频。历史版本留下的错误缓存需重新获取。
- 本次交付没有用户真实音频、DeepSeek 密钥、GPU 或可运行的 Chromium，不能据此声称识别准确率提升或浏览器端到端测试通过。

## 评测与开发

项目测试：`python -m unittest discover -s tests -p "test_*.py"`；扩展核心/消息测试：`npm test`。浏览器脚本需要已安装的 Playwright 和 Chromium。升级器测试单独位于升级包根目录的 `tests/test_upgrade.py`。

效果评测见 `EVALUATION.md`，使用同一段人工参考稿，记录 CER、原正确内容被改错的数量、术语次数、相同字幕 ID 的时间偏差、显式映射后的说话人归属及总耗时。自动化测试通过不代替这些准确率指标。

接口依据：

- CTranslate2 Whisper `num_hypotheses` / `return_scores`：https://opennmt.net/CTranslate2/python/ctranslate2.models.Whisper.html
- faster-whisper 1.2.1 源码：https://github.com/SYSTRAN/faster-whisper/tree/v1.2.1
- WhisperX：https://github.com/m-bain/whisperX
- DeepSeek JSON 输出：https://api-docs.deepseek.com/guides/json_mode/
