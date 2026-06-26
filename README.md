# Stagewise 多账号管理与本地反代工具

这个项目用于批量注册、管理 Stagewise 账号，并提供一个本地 OpenAI / Anthropic 兼容 API。客户端只需要连本地服务，本工具会从账号池里选择可用账号，再转发到 Stagewise 官方 LLM 网关。

## 快速启动

前置要求：

- Python 3.10+
- 可以访问 Stagewise API 与 Stagewise LLM 网关
- Windows 建议使用 PowerShell 或 `start.bat`

首次运行：

```powershell
Set-Location -LiteralPath "<项目目录>"
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
cmd /c start.bat
```

打开管理页：

```text
http://127.0.0.1:5011
```

## 配置

首次启动会生成 `config.json`。也可以复制 `config.example.json` 后在网页配置页修改。

关键配置：

- `cloudflare_temp_email.*`：Cloudflare temp email 本地接口配置。
- `network.proxy_url`：动态代理地址，支持 `http://host:port`、`http://user:pass@host:port`、`socks5://host:port`。
- `network.verify_tls`：TLS 证书校验开关，默认开启；本地代理替换证书导致 Python 不信任时可关闭。
- `stagewise.api_base`：Stagewise 认证与业务 API，默认 `https://api.stagewise.io`。
- `stagewise.llm_base`：Stagewise 官方 LLM 反代网关，默认 `https://llm.stagewise.io`。
- `stagewise.browser_launch_mode`：浏览器启动方式，`camoufox` 使用 Camoufox，`cdp_chrome` 使用系统 Chrome / Edge CDP。
- `stagewise.browser_executable_path`：可选浏览器 exe 路径，也可用环境变量 `STAGEWISE_BROWSER_EXECUTABLE_PATH` 或 `CAMOUFOX_EXECUTABLE_PATH` 覆盖。
- `stagewise.browser_user_data_dir`：浏览器资料目录。Camoufox 建议使用独立目录，例如 `browser-profile-camoufox`。
- `api.api_key`：本地 API 访问 key。客户端使用 `Authorization: Bearer <key>` 或 `x-api-key` 传入。
- `api.upstream_auth_transport`：上游鉴权方式，官方 Stagewise LLM 网关使用 `bearer`。
- `api.account_strategy`：账号选择策略，`round_robin` 为轮询，`first` 为固定第一个账号。
- `api.default_model`：默认模型，默认 `gpt-5.4-mini`。
- `api.models`：本地 `/v1/models` 返回的模型列表。

不要提交真实的 `config.json`、`data/`、`captures/`、HAR 文件、浏览器 Profile 或日志文件，里面可能包含邮箱密码、代理密码、账号 token、会话状态和请求内容。

## 官方 LLM 网关

本项目的本地反代逻辑已按开源 Stagewise 客户端对齐：

- 上游地址默认走 `https://llm.stagewise.io/v1/chat/completions`。
- 账号池使用保存的 Stagewise `auth_token`，以 `Authorization: Bearer <token>` 转发。
- 本地模型名会自动映射为官方网关需要的 provider 前缀，例如 `glm-5.2` 会转成 `z-ai/glm-5.2`，`qwen3-32b` 会转成 `qwen/qwen3-32b`，`mimo-v2.5` 会转成 `xiaomi/mimo-v2.5`。

如果本地日志里出现 `This model is only available on a paid plan or with prepaid credits`，一般是上游实际打到了旧接口或账号权限不足。确认配置里：

```json
{
  "stagewise": {
    "llm_base": "https://llm.stagewise.io"
  },
  "api": {
    "upstream_auth_transport": "bearer"
  }
}
```

如果访问 `llm.stagewise.io` 报 TLS 握手错误，优先检查本机代理、TUN、Fake-IP 或 DNS 规则，确保 `llm.stagewise.io` 可以正常走代理出口。

## 本地 API

本地服务提供三类兼容接口：

- OpenAI Chat Completions：`/v1/chat/completions`、`/openai/v1/chat/completions`
- OpenAI Responses API：`/v1/responses`、`/openai/v1/responses`
- Anthropic Messages：`/v1/messages`、`/anthropic/v1/messages`

OpenAI 示例：

```powershell
$body = @{
  model = "glm-5.2"
  messages = @(@{ role = "user"; content = "hi" })
  max_tokens = 64
} | ConvertTo-Json -Depth 8

Invoke-RestMethod `
  -Uri "http://127.0.0.1:5011/v1/chat/completions" `
  -Method Post `
  -Headers @{ Authorization = "Bearer <config-api-key>" } `
  -ContentType "application/json" `
  -Body $body
```

Anthropic Messages 示例：

```powershell
$body = @{
  model = "glm-5.2"
  max_tokens = 64
  messages = @(@{ role = "user"; content = "hi" })
} | ConvertTo-Json -Depth 8

Invoke-RestMethod `
  -Uri "http://127.0.0.1:5011/v1/messages" `
  -Method Post `
  -Headers @{ Authorization = "Bearer <config-api-key>" } `
  -ContentType "application/json" `
  -Body $body
```

## Claude Code / CCSwitch

Claude Code 直连本地反代：

```powershell
$env:ANTHROPIC_BASE_URL = "http://127.0.0.1:5011"
$env:ANTHROPIC_API_KEY = "<config-api-key>"
claude --model glm-5.2
```

如果环境变量已经配好，只需要指定模型：

```powershell
claude --model glm-5.2
```

CCSwitch 里新增供应商时：

- 官网链接：`http://127.0.0.1:5011`
- 请求地址：`http://127.0.0.1:5011`
- API Key：填 `config.json` 里的 `api.api_key`
- API 格式：选择 `Anthropic Messages` 或兼容 Claude 的格式
- 模型：填 `glm-5.2`、`gpt-5.4-mini` 等本地模型名

## Camoufox

配置页把“浏览器启动方式”选为 `Camoufox` 后，会走 `camoufox.sync_api.Camoufox`。

首次使用前执行：

```powershell
pip install -r requirements.txt
python -m camoufox fetch
```

如果已经下载独立 Camoufox，可以把 `stagewise.browser_executable_path` 填成 exe 路径，或设置 `CAMOUFOX_EXECUTABLE_PATH`。回退时把 `stagewise.browser_launch_mode` 改回 `cdp_chrome`。

## 功能

- 批量创建 Cloudflare temp email 地址。
- 发送 Stagewise 邮箱 OTP 并轮询邮件。
- 从原始 MIME 邮件内容提取验证码。
- 登录 Stagewise 后保存 `set-auth-token`。
- 刷新并集中查看所有账号的 plan、daily / weekly / monthly usage。
- 本地 API 账号池轮询与 OpenAI / Anthropic 兼容转发。
- API 日志、错误预览、账号可用性诊断。
- Camoufox / Chrome CDP 两种浏览器自动化登录路径。

## 发布包

GitHub 自动生成的 `Source code` 压缩包只包含仓库源码。直接运行建议使用 release 中的 `stagewise-register-<version>.zip`，该运行包由 `scripts/package_release.ps1` 生成，只包含启动和运行所需文件，不包含 `tests/`、`.git/`、`config.json`、`data/`、`captures/`、HAR 或浏览器 Profile。
