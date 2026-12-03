# 课堂字幕对照评测

`evaluate_transcripts.py` 只使用 Python 标准库，在本机读取字幕 JSON；不调用模型或 API，不上传音频，不读取密钥。示例 `examples/evaluation-reference.json` 是人工构造的格式演示，不是准确率证据。

## 准备同一段参考稿

选一段约 10–15 分钟的真实课堂，包含专业术语、英文、老师讲解和学生提问。所有实验稿必须覆盖同一段音频、使用同一时间原点。先导出一份 JSON，复制为 `reference.json`，逐句回听校正文字、开始/结束时间及说话人，作为人工参考。不要根据某个模型的合理解释替老师补话。若听不清，缩小评测范围或明确另行记录；不要把猜测当真值。

人工参考与同一初稿的纠错版本应保留原 cue ID；变更 `text`、`start`、`end`、`speaker` 即可。独立 ASR 可能改变切段和 ID，此时只比较报告的 `overall.cer`；按 ID 统计的逐句错误、时间误差、说话人归属和“改错数”不再具有相同语句的含义。工具不会假装完成跨系统语句匹配。

## 四组实验

| 文件 | 实验 | 需要固定的条件 |
| --- | --- | --- |
| `small.json` | 当前 small 初稿 | 同一音频样本 |
| `stronger.json` | 更强单一 ASR 初稿 | 相同语种、音频预处理与范围 |
| `single-edit.json` | 单一初稿加语言模型纠错 | 相同术语上下文与 DeepSeek 模型 |
| `multi-edit.json` | 多候选加受约束纠错 | 相同术语上下文与 DeepSeek 模型 |

本版校对功能生成候选和待审核建议；**评测器只统计顶层 `segments`，待审核建议不视为已经采用。** 导出审核后的字幕为 `multi-edit.json`。另外记录识别、API、人工审核分别耗时多久；脚本仅从导出的字幕无法测量运行时间或 API 费用。

受约束候选实验已在插件中提供。四组对照是实验设计，并不意味着插件自动运行了所有四种方法；其他组需要分别生成对应稿件。建议先比较现有初稿和多候选审核后的结果，再扩展对照。

在项目目录运行（文件路径按实际位置调整）：

```powershell
& ".\.venv\Scripts\python.exe" ".\evaluate_transcripts.py" `
  --reference ".\reference.json" `
  --baseline ".\small.json" `
  --hyp "small=.\small.json" `
  --hyp "multi=.\multi-edit.json" `
  --output ".\evaluation-report.json"
```

可以重复添加 `--hyp "标签=文件路径"`。有空格的整个参数放在引号内。`--baseline` 必须是对应的纠错前版本；若 `multi-edit.json` 从 stronger 生成，应改用 stronger 作 baseline。报告同时输出到控制台和指定文件。不会覆盖任何输入文件。

## 读报告

- `overall`：将所有字幕按文件顺序拼接后的字符编辑距离。`cer = (substitutions + deletions + insertions) / reference_characters`，越小越好；可以超过 1。参考为空时 CER 为 `null`，仍明确列出插入数。
- `cue_ids`：共有、缺失、额外 ID 及参考覆盖率。缺失和额外字幕的文本仍纳入整体 CER，没有被过滤掉。
- `by_cue`：按相同 ID 独立比较，并把缺失记作删除、额外记作插入。切段改变时，该数可能高于整体 CER，不能把它当作纯文字识别水平。
- `baseline_comparison.correct_to_incorrect_count`：纠错前整条正确、纠错后不再正确的条数；整条删除也算改错。`incorrect_to_correct_count` 为原本错误或缺失、后来整条正确的条数。它们是句条数，不能代替逐字错误率。
- `timing`：只对共有 ID 计算起点、终点的平均绝对偏差（秒）。同时看 `cue_ids.reference_coverage`；缺失字幕不能因为没有计时误差就视为准确。
- `speakers`：没有显式映射时不评分。有映射时只计算共有且参考已标注的 cue 的说话人归属错误率，同时报告覆盖率、缺失和无法映射数。这不是按时间加权的 DER，不评估重叠语音分离质量。

归一化使用 Unicode NFKC，忽略空白和一般标点；保留大小写、否定词、数字、Unicode 数学符号、`+-*/%=<>^_{}[]()|\`，以及数字之间的小数点、逗号、冒号。`不可判定/可判定`、`1.5/15`、`x-1/x+1` 因而仍会计错。不同工具可能采用不同归一化和等价编辑路径；比较数值时应使用同一脚本。脚本不做繁简转换、数字口语改写、公式等价或同义词归一化。

为避免长课逐字矩阵占用过多时间，去除完全相同的前后缀后，剩余字符矩阵超过 2500 万格会拒绝评测。应对所有实验使用同一段短样本；程序不会偷偷改成近似距离。

## 可选：术语与说话人映射

`--terms terms.txt` 接受每行一个术语；也可用 JSON 数组或 `{"terms":["规约","不可判定"]}`。术语评分只比较各词的非重叠出现次数，给出次数匹配的 precision/recall；即使数量相同，也可能用错语境，需要回听核对。

`--speaker-map speaker-map.json` 接受一个共用映射，或按实验标签指定映射。参考稿使用手动标定的 `speaker` ID，不依赖显示名称：

```json
{
  "small": {"SPEAKER_00": "teacher", "SPEAKER_01": "student"},
  "multi": {"SPEAKER_00": "teacher", "SPEAKER_01": "student"}
}
```

映射中的键必须来自该实验的声音聚类，值必须对应人工参考的说话人 ID；先回听确认，不能把不同模型的 `SPEAKER_00` 自动视为同一个人。参考中的 `UNKNOWN` 或空标签不参与说话人评分。

最终判断应同时看字符错误、术语和否定词等关键错误、原正确稿被改错的次数、人工审核时间和费用。合成示例与单次测试均不能证明真实课堂准确率已经提高。
