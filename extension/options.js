'use strict';
const $ = s => document.querySelector(s);
async function run(action, extra = {}) {
  $('#status').textContent = '连接中…';
  try {
    const r = await chrome.runtime.sendMessage({action, ...extra});
    if (!r?.ok) throw new Error(r?.error || '扩展通信失败');
    const h = r.data;
    $('#status').textContent = `服务已连接 · ${h.version}\nFFmpeg：${h.ffmpeg?'已安装':'未安装'}\nWhisperX：${h.whisperx?'已安装':'未安装'}\n说话人分离：${h.diarization_configured?'已配置 HF_TOKEN（模型权限待实测）':'未配置 HF_TOKEN'}\nDeepSeek：${h.deepseek_configured?'已配置密钥（有效性待调用验证）':'未配置密钥'}`;
    $('#token').value = '';
  } catch(e) { $('#status').textContent = e.message; }
}
$('#pair').addEventListener('click', () => run('PAIR', {token: $('#token').value}));
$('#check').addEventListener('click', () => run('HEALTH'));
$('#auth-check').addEventListener('click', async () => {
  const output = $('#auth-status'); output.textContent = '检查中…';
  try {
    const r = await chrome.runtime.sendMessage({action: 'AUTH_STATUS'});
    if (!r?.ok) throw new Error(r?.error || '扩展通信失败');
    output.textContent = JSON.stringify(r.data, null, 2);
  } catch(e) { output.textContent = e.message; }
});
