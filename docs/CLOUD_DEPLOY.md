# GitHub Actions + Pages 云端部署

本方案不需要购买服务器或域名。不修改原有采集器、模型分析、评分、日报渲染与数据库结构。需要 GitHub Actions、GitHub Pages、私有 Cloudflare R2，以及现有 TikHub 和 OpenAI 兼容模型 API。使用方承担实际 API 与云存储用量；R2 免费额度并非无限，启用账户可能要求支付方式。

## 1. 在自己的 Fork 合并代码

本改动先提交到 feature/cloud-radar。先检查 PR 和离线测试，再由仓库所有者自行合并到 main。
GitHub 的 schedule 和 workflow_dispatch 要求工作流存在于默认分支；不能仅靠功能分支开启日常任务。
功能分支 push 只执行离线测试，不调用外部 API，不发布站点，不写 R2。

## 2. 创建私有 R2 Bucket

Cloudflare Dashboard → R2 → Create bucket，选择 Standard 存储，新建专用 bucket，例如 intel-radar-private。
关闭公开访问（不启用 r2.dev 或自定义域名）；不要与其他应用共用凭据。
进入 Manage R2 API tokens，创建仅针对该 bucket 的 Object Read & Write token，获取 Access Key ID、Secret Access Key 和 S3 endpoint。

官方说明：https://developers.cloudflare.com/r2/get-started/cli/

在 GitHub Fork → Settings → Secrets and variables → Actions 中设置：

### Repository secrets

| Name | Value |
|---|---|
| TIKHUB_API_KEY | TikHub 的 API Key |
| LLM_API_KEY | 模型服务的 API Key |
| R2_ACCESS_KEY_ID | R2 Access Key ID |
| R2_SECRET_ACCESS_KEY | R2 Secret Access Key |

不要填写在代码、公开 Issue、日志或 .env 提交里。ChatGPT/Claude 的聊天订阅不等于 API 额度。
程序使用 GitHub 自带 GITHUB_TOKEN，不需要额外 PAT。

### Repository variables

| Name | Value |
|---|---|
| R2_BUCKET | 例如 intel-radar-private |
| R2_ENDPOINT | 控制台给出的 S3 HTTPS endpoint，例如 https://ACCOUNT_ID.r2.cloudflarestorage.com（不带 bucket 路径） |
| LLM_BASE_URL | 服务商的 OpenAI 兼容 Chat Completions base URL，例如 https://api.openai.com/v1（不包括 /chat/completions） |
| LLM_MODEL | 服务商支持的实际模型 ID（需要支持 max_tokens、temperature 和模型所需参数） |
| LLM_EXTRA_BODY | 可选，服务商要求的额外 JSON 参数；默认留空 |
| RADAR_SITE_NAME | 可选，日报站名 |
| ENABLE_RADAR_SCHEDULE | 首次验证完成前不配置或设 false；成功后设为 true |

## 3. 开启 Pages 与 Actions

Fork → Settings → Pages → Build and deployment → Source 选择 GitHub Actions。
如 Actions 提示禁用，请在 Actions 标签页先启用工作流。
在 Settings → Environments → github-pages 保持仅允许默认分支发布。
站点地址以 Pages 设置实际显示为准，通常是 https://<GitHub用户名>.github.io/gary-intel-radar/。
**这是公开日报**，任何获得链接的人都可能浏览；noindex 不是访问控制。如果不希望公开，请不要使用此 Pages 发布方案。

官方说明：https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site

## 4. 手动运行与定时

在 Actions → Radar daily and Pages → Run workflow（选择 main）：

* verify（默认）：只跑离线测试，无 TikHub/LLM/R2 调用，不发布。
* initialize：仅首次、R2 上 radar-state/ 前缀完全为空时使用。会有 TikHub/模型费用，生成报告，验证数据库，备份并发布。
* run：从私有 R2 恢复历史，重新采集和分析今天的数据（会收费），保存新快照并发布。
* publish：恢复已有快照并重新发布 Pages，不调用 TikHub 或模型，适用于发布失败后的重试。

首次 initialize 成功且确认 Pages 可访问后，把 ENABLE_RADAR_SCHEDULE 设为 true。
每天 UTC 00:00（北京时间 08:00）触发，GitHub 可能延迟，不保证精确到分钟。
计划执行使用原项目的 --if-missing，若当天已有日报则不重复调用付费 API；手动 run 可强制刷新。
公开仓库长期不活跃（60 天）可能被 GitHub 自动暂停 schedule，需要在 Actions 中检查并恢复。
需要暂停时，将 ENABLE_RADAR_SCHEDULE 改成 false 或禁用 workflow。

官方说明：https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule

## 5. 历史数据与故障保护

R2 仅使用一个写入者（此 Fork 默认分支 workflow），不要用其他程序并行写 radar-state/。
* 每次使用临时目录，恢复 latest.json 指向的快照，验证长度、SHA-256 和 SQLite quick_check、必要表。
* 快照包括 SQLite 在线备份生成的 radar.db、整个已生成 site（含历史页面和封面缓存），不含密钥、.env 或日志。
* 历史快照保存于 radar-state/snapshots/<GitHub run ID>-<attempt>.tar.gz；先上传完整快照，再更新最新指针 latest.json；不会覆盖上一份快照。
* 只有状态保存成功才会提交 Pages artifact。只上传 site/，不把 SQLite、运行日志和私有存储凭据发布到 Pages。
* 同一 workflow 的运行串行化，不取消已运行的任务。恢复报错、DB 损坏、无今日数据或无采集项时停止，不会从空数据库继续执行。
* 原项目可能把部分来源失败标记为 partial 或仅记录收集错误。对于有内容的报告仍保留原行为、发出 Actions 警告；这不代表平台覆盖完整。检查日志，必要时手动 run。
* 如果 API 已调用但快照保存失败，重新 run 可能重复付费。先排查 R2；若最新指针已更新但 Pages 发布失败，使用 publish，不要重复采集。

恢复操作：在 R2 确认需要恢复的快照，下载并验证 SHA-256 后，备份现有 latest.json；将其替换成合法 JSON，如：
    {"version":1,"key":"radar-state/snapshots/123-1.tar.gz","size":123456,"sha256":"<64位十六进制校验值>"}
size 必须为压缩包字节数，sha256 为压缩包真实哈希。再运行 publish。不要随意删除指针；即使指针丢失，只要之前有快照，initialize 也会拒绝清空历史。
若首次快照上传成功而首次指针写入失败，按上述流程重建指针，避免重复收费。

R2 快照是全量备份，体积会增长。定期查看存储量，手动清理不再需要的旧快照（务必保留 latest.json 指向的对象及若干历史备份）；不要给整个前缀设置无条件过期规则。若业务增长，可另行设计增量备份。
GitHub-hosted runner 并非完整服务器，不适合持续监听。本方案只提供静态日报、不运行 MCP 服务，不含飞书推送。

## 6. 验证与费用

本地离线验证：Python 3.12，运行 python -m unittest discover -s tests。
云端第一轮先 verify，检查全部成功，再 initialize，检查 restore、collect、save、deploy 四步，以及 Pages 日报、私有 R2 的最新指针和快照。
次日再 run，确认 SQLite 历史和旧页面保留。
原仓库的 TikHub 预算上限保留为估算 170 次、0.40 美元；实际扣费应以平台账单为准，额外溯源、模型费用另计。R2、GitHub Pages 与 Actions 也有各自的用量限制。
