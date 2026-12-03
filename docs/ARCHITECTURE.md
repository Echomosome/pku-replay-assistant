# 实现与适配说明

## 总体分工

扩展在真实播放器 iframe 的隔离世界中操作 DOM；扩展后台读取登录 Cookie、调用学校接口；本机服务承担耗时媒体处理、识别与笔记任务。

本机 HTTP 服务仅监听 `127.0.0.1:8765`，请求需本机配对令牌，校验 Host 与 Origin。未开放任意 URL 代理、任意文件读取或网页到本机的通用消息桥。扩展后台操作枚举固定，不能由页面传入任意接口路径。没有往 MAIN world 注入代码，也不读取 `__vue__`：附件已经证明 HTMLVideoElement 足以控制播放。

## 真实接入链路

`videoList.action` 的链接进入 `playVideo.action` 外壳，外壳 iframe 走学校正常 CAS 授权，再到 `onlineroomse.pku.edu.cn/player`。扩展不重建签名登录 URL、不获取 IAAA 密码。

后台从实际发送消息的播放器 URL 取 `course_id/sub_id/app_id/auth_data`；读取可作用于 `yjapise.pku.edu.cn` 的 `_token`，对值进行有限次 URL 解码和 JWT 正则提取，不执行 PHP/Yii 反序列化内容。调用真实的 get-sub-info-by-auth-data，并严格选择当前 `sub_id` 的条目。

`sub_content` 可以是 JSON 字符串或对象；`save_playback.contents` 可以是字符串、数组或对象。归一化后媒体需位于已验证 HTTPS `resourcese.pku.edu.cn`，其他域名报错，待有新证据后再增加适配。服务端对媒体、清单、分段、密钥与每一跳重定向使用同一域名约束。

平台转写接口用于检测，不自动消费未经验证的非空时间字段；此次样本的 `time/zhtext/entext` 全为空，文字不存在。将来有非空样本后再确定单位、时间基准与结束时间语义。

## 媒体与时间轴

- MP4：处理 HTTP 200 完整响应和 206 连续 Range，校验每块起止、总长与实际字节数。不把前一块重复拼接，不把残缺下载送入识别。
- HLS：支持回放 MPEG-TS 清单，普通分段与 AES-128 CBC，处理媒体序号 IV、显式 IV、密钥轮换、METHOD=NONE、相对 URI，以及有限层级的主清单。每个密钥声明有独立缓存键。
- 普通 AES-128 仅使用当前登录用户可以取得的资源密钥；不支持 SAMPLE-AES、DRM 或访问控制绕过。
- 不支持 fMP4 EXT-X-MAP、BYTERANGE、时间线 DISCONTINUITY、直播清单；遇到时停止，不把错误时间轴伪装成成功。独立音轨组、外部 CDN、新媒体结构也需要新样本适配。
- FFmpeg 只读取本机文件，不接收网络 URL、Cookie 或 JWT 命令行参数。输出 16 kHz 单声道 PCM WAV，使用 `aresample=async=1:first_pts=0` 保留开头音轨延迟及时间空隙；不裁静音，不用剪辑后相对时间代替视频时间。
- 对 `video.currentTime` 的单位一律为秒；字幕、笔记定位与导出都使用同一组 `start/end`。不把疑似 100ns 的 `contents_duration` 当作已验证的时间转换依据。
- 视频端使用 `#cmc_player_video` 的 `currentTime/playbackRate/play/pause`。字幕用原生 TextTrack / VTTCue，播放器 DOM 更换后重新附着。

## 中文 ASR 与说话人

WhisperX 使用中文 ASR、Silero VAD、中文对齐模型；语音识别、强制对齐、说话人分离分阶段释放模型，避免同时常驻多个大模型。模型下载与依赖安装需联网，音频推理在本机进行。禁用 Hugging Face 与 pyannote 的可配置遥测。

对齐后的词按说话人改变、句末、长度拆为可读字幕。词缺少时间时保留完整原句，标记 `segment_needs_review`；不插值制造字词级精度。对齐失败时仍能保留 ASR 句段结果并给出警告。

pyannote 在整课音频上分离后，将说话人赋给词再拆字幕，避免各 ASR 分块独立聚类导致编号漂移。同一编号不跨课自动匹配身份。分离失败不替换成单一“教师”，而是保留未知与警告；用户可手动添加说话人并修改每句归属。

## 字幕数据与保存

```json
{
  "schema_version": 1,
  "course_id": "12345",
  "sub_id": "67890",
  "lesson_key": "12345:67890",
  "revision": 1,
  "title": "课程与课次标题",
  "source": "whisperx",
  "speakers": {"SPEAKER_00": "用户确认的名称"},
  "segments": [{
    "id": "s000000",
    "start": 600.25,
    "end": 604.5,
    "text": "示例文字，不是真实课程转写",
    "speaker": "SPEAKER_00",
    "timing_quality": "forced_alignment"
  }],
  "warnings": []
}
```

字幕 ID 在编辑中稳定，起止时间可改，条目按开始时间排序。保存采用线程锁、临时文件、原子替换、revision 检查；ASR 任务也以提交时的版本保存，任务期间手工编辑不会被后台静默覆盖。对字段做白名单净化，登录信息与媒体 URL 不进入持久化文档。

笔记绑定全部字幕与说话人表的 hash；任一修改都使旧笔记失效。JSON 导入必须与当前课程 / 课次一致，需人工确认并保存；导入的笔记不绕过来源校验。

## DeepSeek 笔记

DeepSeek 与 ASR 职责独立：只有点击按钮并勾选费用与数据发送同意后才建任务。密钥留在本机环境，不放扩展或页面里。

按约 14000 字符分批，覆盖全部字幕，不截取前半节课冒充全课摘要。每批只发送字幕 `id/text/speaker`，不发送标题、时间、Cookie、授权 URL、JWT、音频或用户填写的说话人姓名。课堂文字本身可能包含个人信息，须由用户决定是否发送。

使用官方 Chat Completions + JSON Output；校验有效 JSON、正常完成状态、分类字段及每个引用 ID 必须来自该输入批。字词引用存在只表示可回查来源，不表示模型理解与公式已被证实。公式强制标记 `needs_review=true`；字幕中无根据时要求留空。模型不能自行创建视频时间，时间由本机通过 ID 映射。

逐批摘要保留各自来源，不额外付费生成未核验的全课综述。没有后台自动重试付费请求，调用超时、空 JSON、截断或无效引用直接报错。若后面批失败，本次整套笔记不覆盖已保存笔记；已经发生的 API 费用仍可能存在。

## 任务与限制

单工作线程处理耗时任务，最多排队 8 个；同一课次避免同时提交多个任务。内存任务队列不持久化 Cookie、URL、密钥。服务重启会丢失队列与任务状态，不能断点续跑，已保存字幕和 WAV 保留。

下载和 FFmpeg 可中途取消；WhisperX / DeepSeek 阻塞调用在当前阶段结束后检查取消标记，不保证立即停止计算或撤销已发生费用。当前不限制模型阶段总运行时间，也未对真实 2 小时课程测量峰值 RAM/VRAM。

## 官方依据

- [Chrome content scripts：隔离世界与 all_frames](https://developer.chrome.com/docs/extensions/develop/concepts/content-scripts)
- [Chrome 跨域请求与后台 host permissions](https://developer.chrome.com/docs/extensions/develop/concepts/network-requests)
- [WhisperX 官方仓库与限制](https://github.com/m-bain/whisperX)
- [WhisperX PyPI 稳定版](https://pypi.org/project/whisperx/3.8.6/)
- [DeepSeek JSON Output](https://api-docs.deepseek.com/guides/json_mode/)
- [DeepSeek Chat Completions](https://api-docs.deepseek.com/api/create-chat-completion/)
- [RFC 8216：HLS 密钥、IV 与媒体序号](https://www.rfc-editor.org/rfc/rfc8216)

教学网专有接口与 DOM 的依据是本次附件，不是公共文档；详见逐项读取记录。
