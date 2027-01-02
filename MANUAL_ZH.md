# CatChat 使用手册（深度用户 & AI Agent 速查版）

> 本文档面向希望深度定制 CatChat 的用户，以及协助用户运维/配置本项目的 AI Agent。
> 如需快速了解产品功能与首次安装，请先阅读 [README_ZH.md](README_ZH.md)。

---

## 0. 目录与核心文件速查（AI Agent 30 秒定位地图）

| 路径 | 作用 | 是否可直接编辑 |
| :--- | :--- | :--- |
| `.env` | 服务端端口、管理员账号、JWT 密钥、默认模型、联网搜索 Key、世界状态实验参数 | ✅ 修改后执行 `catchat restart` |
| `bots.yaml` | 全局时区、模型提供商池（`providers`）、默认 LLM 参数、每位伙伴的初始配置与社交驱动 | ✅ 修改后执行 `catchat restart` |
| `bots/_runtime_overrides.json` | 管理员在 Android App 内热修改的配置（**优先级高于 `bots.yaml`**） | ⚠️ 推荐在 App 内修改；手工修改需注意 JSON 格式并重启 |
| `bots/<bot_id>/AGENT.md` | 伙伴行为规范与工作方式 | ✅ 可直接编辑（下次压缩或 `/compact` 后刷新进系统前缀） |
| `bots/<bot_id>/SOUL.md` | 伙伴核心人设、性格、语气与背景故事 | ✅ 可直接编辑 |
| `bots/<bot_id>/MEMORY.md` | 伙伴长期记忆快照（日常由策展自动维护） | ✅ 可人工增补/清理 |
| `bots/<bot_id>/USER.md` | 伙伴对你的称呼、偏好与画像笔记 | ✅ 可人工修订 |
| `bots/<bot_id>/skills/` | 伙伴的独立技能库与 `registry.json` 索引 | ✅ 可手动新增或通过对话沉淀 |
| `bots/<bot_id>/journal/` | 按日记录的伙伴日记 | ✅ 只读查阅或微调 |
| `bots/<bot_id>/workspace/` | 伙伴工具工作目录（发图、读写文件、Shell 默认起始目录） | ✅ 放入图片/素材可供伙伴发送 |
| `bots/<bot_id>/sessions.sqlite` | 伙伴终身唯一 Session、事件流、定时提醒、离线游标 | ❌ 请勿手改，备份请用 `catchat backup` |
| `data/chat.sqlite` | 聊天服务端数据库（用户、Bot、会话、消息、动态广场、世界状态地点与别名表） | ⚠️ 常规操作走 App/API；预置世界地点见第 5 节 |
| `web_app/` & `chat_server/web_dist/` | 移动优先 Web / PWA 客户端源码与预编译静态产物（服务端 `8787` 端口同源自动托管，普通部署无需 Node.js） | ✅ 二次开发在 `web_app/` 执行 `npm run build` 更新 `web_dist/` |

---

## 1. 环境变量配置（`.env`）

完整模板见 [.env.example](.env.example)。权限建议保持 `chmod 600 .env`。

### 1.1 基础与服务地址
| 变量名 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `CATCHAT_LANGUAGE` | `zh-CN` | 向导与默认人设模板语言：`zh-CN` / `zh-TW` / `en` |
| `CATCHAT_HOST` / `CATCHAT_PORT` | `0.0.0.0` / `8787` | 聊天服务端监听地址与端口 |
| `CATCHAT_DATA_DIR` | `./data` | 聊天数据库与上传媒体目录 |
| `CATCHAT_TIMEZONE` | `Asia/Shanghai` | 全局 IANA 时区（如 `Asia/Shanghai`、`Asia/Tokyo`、`UTC`） |
| `CATCHAT_RUNTIME_HOST` / `CATCHAT_RUNTIME_PORT` | `127.0.0.1` / `8788` | 运行时控制总线，**严禁暴露公网** |
| `CATCHAT_LAN_URL` / `CATCHAT_PUBLIC_URL` | 空 | 供 `catchat status` 展示及本地打包预填使用 |

### 1.2 模型与联网搜索
| 变量名 | 说明 |
| :--- | :--- |
| `LLM_BASE_URL` / `LLM_API_KEY` | 默认 OpenAI 兼容接口地址与密钥 |
| `LLM_MODEL` / `LLM_TRIAGE_MODEL` | 默认主对话模型 / 轻量分诊模型（可配更便宜快速的模型） |
| `WEB_SEARCH_PROVIDER` | `auto`（按顺序自动尝试 Tavily → Serper → Brave → 免费 DuckDuckGo） |
| `TAVILY_API_KEY` / `SERPER_API_KEY` / `BRAVE_API_KEY` | 可选，配置任意一个即可提升联网检索质量 |

### 1.3 群聊与动态保护阈值
| 变量名 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `CATCHAT_EMERGENCY_MAX_BOT_STREAK` | `15` | 连续纯 Bot 发言熔断上限，防止失控刷屏 |
| `CATCHAT_FEED_BOT_POST_HOURLY_LIMIT` | `6` | 单个伙伴每小时最多主动发帖数 |
| `CATCHAT_MAX_UPLOAD_BYTES` | `26214400` | 单文件上传上限（默认 25 MB） |

---

## 2. 模型提供商池与单 Bot 专属模型

CatChat 支持同时维护多个模型提供商（云端与本地均可混搭），并支持**在手机 App 内热切换生效，无需重启服务**。

### 2.1 在 `bots.yaml` 预配置提供商池
参考 [bots.yaml.example](bots.yaml.example)：

```yaml
providers:
  deepseek:
    base_url: "https://api.deepseek.com/v1"
    api_key: "${LLM_API_KEY}"
    default_model: "deepseek-chat"
  local_ollama:
    base_url: "http://127.0.0.1:11434/v1"
    api_key: "ollama"
    default_model: "qwen2.5:14b"
```

### 2.2 在 Android App 内管理（推荐）
1. **全局模型与提供商池**：打开左上角头像抽屉 → **全局模型与提供商设置**：
   - 在底部「提供商池」点击 **+ 添加提供商** 录入名称、Base URL、默认模型、API Key；
   - 在上方「全局默认 LLM」直接点选任意提供商卡片，可顺手点 **测试连接**，最后点底部保存立即热生效。
2. **给单个伙伴指定专属模型**：点伙伴头像 → 资料页 → **管理员配置** → 打开 **独立模型配置** → 直接从提供商池单选一个提供商（可选覆写具体模型名与分诊模型）→ 保存即生效。
3. **快捷斜杠切换**：在任意与该伙伴的会话中输入 `/model <provider>/<model>` 或 `/model default`（仅管理员可用）。

> **配置优先级**：App 内热保存写入 `bots/_runtime_overrides.json`，启动时自动覆盖 `bots.yaml` 中同名字段。如需彻底以 `bots.yaml` 为准，可先停止服务并清理 `_runtime_overrides.json` 中对应项。

---

## 3. 伙伴人设、社交参数与技能系统

### 3.1 人设与记忆目录
每位伙伴的档案位于 `bots/<bot_id>/`：
- 修改性格、说话风格、背景故事：编辑 `SOUL.md`。
- 修改行为底线或通用规则：编辑 `AGENT.md`。
- 补充伙伴对你的了解（昵称、作息、禁忌）：编辑 `USER.md`。
- 编辑完 `AGENT.md` / `SOUL.md` 后，如需在当前会话立刻生效，可在聊天框发送 `/compact` 触发刷新。

### 3.2 社交驱动与心跳配置（`social` & `heartbeat`）
既可在 `bots.yaml` 编辑，也可在 App「伙伴资料页 → 管理员配置」拖动滑块热调：

| 参数 | 范围 | 含义 |
| :--- | :--- | :--- |
| `group_reply_threshold` | `0–100` | 群聊回复门槛（**越高越安静/克制**，越低越爱插话） |
| `feed_reply_threshold` | `0–100` | 广场动态互动门槛（越高越克制） |
| `turn_continuation_drive` | `0–100` | 句尾续话抛球欲望（低值时说完即自然收尾，不刻意反问） |
| `proactive_feed_post_drive` | `0–100` | 心跳唤醒时主动发广场动态的倾向 |
| `proactive_dm_drive` | `0–100` | 心跳唤醒时主动发私聊找你的倾向 |
| `heartbeat.quiet_hours_start` / `end` | `"23:30"` / `"08:00"` | 免打扰时段（按伙伴时区生效，期间不主动打扰） |
| `enable_web` / `enable_shell` | `true` / `false` | 按伙伴独立控制联网搜索与受控主机命令权限 |

### 3.3 技能系统（`bots/<bot_id>/skills/`）
每个技能由一条索引（`registry.json`）与对应说明文件组成：
- **查看与管理**：在聊天中输入 `/skills` 查看列表、`/skills show <slug>` 查看详情、`/skills archive <slug>` 归档旧技能（管理员）。
- **直接调用**：输入 `/skill:<slug>` 提醒伙伴使用指定技能。
- **手动编写技能**：在 `bots/<bot_id>/skills/<slug>.md` 写好清晰步骤，并在 `registry.json` 注册 `status: "active"` 与简短 `summary`，下次 `/compact` 后即进入伙伴技能索引。

---

## 4. 内置猫系表情与表情包收藏

- **用户端**：聊天输入栏点笑脸按钮可切换 5 个标签页：**猫娘（20 枚）/ 收藏 / 白猫（9 枚）/ 橘猫（9 枚）/ 线猫（9 枚）**。单发 1–3 枚猫系表情会自动放大呈现；长按聊天图片或点击全屏看图器右下角星标均可一键收藏为本地表情包（也可在收藏栏点 `+` 从相册导入）。
- **Bot 端**：系统已自动告知伙伴以下 20 枚哈基米猫娘短码，伙伴会在合适语境下克制穿插（无需手工写入人设）：
  `[猫娘撒娇]` `[猫娘开心]` `[猫娘星星眼]` `[猫娘心动]` `[猫娘笑哭]` `[猫娘得意]` `[猫娘害羞]` `[猫娘调皮]` `[猫娘贴贴]` `[猫娘点赞]` `[猫娘委屈]` `[猫娘大哭]` `[猫娘生气]` `[猫娘震惊]` `[猫娘流汗]` `[猫娘疑惑]` `[猫娘晕了]` `[猫娘困了]` `[猫娘酷]` `[猫娘馋了]`

---

## 5. 世界状态引擎与手动配置地点（`feat/world-state-engine` 分支）

### 5.1 开启与开关说明
1. **推荐开启方式**：管理员在 Android App 左上角抽屉直接打开 **「共享世界状态」** 开关（写入数据库 `app_settings`，立即热生效并广播给所有在线伙伴与客户端）。
2. **`.env` 进阶参数**：
   | 变量 | 默认值 | 说明 |
   | :--- | :--- | :--- |
   | `CATCHAT_WORLD_STATE_ENABLED` | `false` | 首次启动初始默认值（App 内切换后会以数据库持久化值为准） |
   | `CATCHAT_WORLD_EN_ROUTE_DEFAULT_SECONDS` | `25` | 伙伴赶路默认耗时秒数（5–300），到点由服务端自动切换为到场 |
   | `CATCHAT_WORLD_EVENT_ONGOING_TTL_SECONDS` | `150` | 持续现场动作默认保留秒数（30–600） |
   | `CATCHAT_WORLD_EVENT_EXTRACT_ENABLED` | `true` | 现场对话中括号动作旁路捕捉开关 |
   | `CATCHAT_WORLD_FALLBACK_ENABLED` | `false` | 常规对话中未显式调用位置工具时的异步兜底提取（按需开启） |
   | `CATCHAT_WORLD_PROPOSAL_TTL_MINUTES` | `20` | 邀约提案默认过期分钟数 |

### 5.2 如何查看与手动配置世界地点（`world_places` & 别名）
正常情况下你**不需要手动配置任何地图**——伙伴提及地点时，系统会自动复用已有地点或创建开放地点。

如果你希望**提前预置一套固定的世界地点与别名**（例如预设「图书馆」「学校实验室」「咖啡馆」「客厅」并把「主楼实验室」「校实验室」绑定为别名），请按以下方法操作：

1. **先巡检当前世界与已有地点**：
   ```bash
   catchat world inspect
   ```
   输出包含当前地点版本号 `placesVersion`、全部开放地点（含 `scope` 与别名 `aliases`）、所有角色当前位置/在途倒计时、活跃现场临时群 `worldChats` 与活跃现场动作 `worldEvents`。

2. **手动向 `data/chat.sqlite` 预置地点与别名**（建议先 `catchat backup` 备份）：
   - 地点表：`world_places(id, normalized_name, display_name, visibility, scope, owner_actor_key, created_at, updated_at)`
     - `visibility`：`'open'`（公共开放空间，同处会触发相遇与现场群）或 `'private'`（私密空间，不拉现场群）
     - `scope`：`'local'`（具体可面对面聊天的房间/小空间，**只有开放 `local` 地点会建现场群**）或 `'area'`（大区域如“市中心/校园”，不建现场群）
   - 别名表：`world_place_aliases(normalized_alias, place_id, raw_alias, created_at)`
   - **重要**：直接往 SQLite 插入或修改地点/别名后，务必顺手把 `app_settings` 里的 `world_places_version` 加 1，让运行中的伙伴立即刷新地点缓存：

   ```bash
   sqlite3 data/chat.sqlite "
   INSERT OR IGNORE INTO world_places
     (id, normalized_name, display_name, visibility, scope, owner_actor_key, created_at, updated_at)
   VALUES
     ('place:实验室', '实验室', '实验室', 'open', 'local', NULL, strftime('%s','now')*1000, strftime('%s','now')*1000);

   INSERT OR IGNORE INTO world_place_aliases
     (normalized_alias, place_id, raw_alias, created_at)
   VALUES
     ('学校实验室', 'place:实验室', '学校实验室', strftime('%s','now')*1000),
     ('校实验室', 'place:实验室', '校实验室', strftime('%s','now')*1000);

   UPDATE app_settings
     SET value = CAST(COALESCE(value, '0') AS INTEGER) + 1
     WHERE key = 'world_places_version';
   "
   ```

3. **设置伙伴的日常常驻点与作息**：可以直接在聊天中自然告诉伙伴（例如“你平时上午在实验室、晚上回宿舍”），也可以写入对应伙伴的 `SOUL.md`，伙伴会自动同步到世界引擎。

---

## 6. 聊天斜杠指令速查

在任意会话输入框键入 `/` 可唤出快捷菜单：

| 指令 | 权限 | 说明 |
| :--- | :--- | :--- |
| `/help` | 所有人 | 查看全部可用指令 |
| `/status` | 所有人 | 查看伙伴在线状态、当前模型、时区、社交阈值与任务/提醒数 |
| `/skills [list\|show <slug>\|archive <slug>]` | 查/管 | 浏览或查看技能详情（`archive` 需管理员） |
| `/skill:<slug>` | 所有人 | 显式提示伙伴调用某个技能 |
| `/reminders [cancel <id>]` | 所有人 | 查看或取消定时提醒 |
| `/jobs [cancel <job_id>]` | 所有人 | 查看或取消后台长任务 |
| `/model [default\|<model>\|<provider>/<model>]` | 管理员 | 查看或即时切换当前伙伴模型 |
| `/compact` | 管理员 | 立即压缩会话上下文并刷新 `AGENT.md` / `SOUL.md` / 技能索引 |
| `/curate [YYYY-MM-DD]` | 管理员 | 手动触发一次日记与长期记忆整理 |
| `/reset [confirm <code>]` | 管理员 | 重置当前会话上下文（带二次确认码防误触） |

---

## 7. CLI 运维命令全集

| 分类 | 命令 | 说明 |
| :--- | :--- | :--- |
| 部署与自检 | `./deploy.sh` · `catchat init` · `catchat doctor` | 首次部署、重新初始化、全链路健康诊断 |
| 服务控制 | `catchat start` · `catchat stop` · `catchat restart` · `catchat status` | 启停服务端与运行时、查看地址与进程状态 |
| 日志查看 | `catchat logs server -f` · `catchat logs runtime -f` | 实时跟踪服务端或伙伴运行时日志 |
| 伙伴管理 | `catchat bots` · `catchat addbot` · `catchat stopbot <id>` · `catchat startbot <id>` | 列表、新增、暂停、启动伙伴 |
| 回收站 | `catchat delbot <id>` · `catchat trash` · `catchat revivebot <id>` | 删除（保留 30 天）、查看回收站、复活伙伴 |
| 终端聊天 | `catchat` · `catchat chat` | 无需手机，直接在终端与伙伴聊天 |
| 世界巡检 | `catchat world inspect` | 查看世界地点、角色状态、活跃现场群与现场动态 |
| 备份升级 | `catchat backup` · `catchat update --check` · `catchat update` | 一致性热备份与版本检查/升级 |

---

## 8. 常见问题排障

- **手机连不上服务端**：确认手机与主机在同一局域网或已配置公网 HTTPS 代理；填写 `http://<主机局域网IP>:8787`，不要填 `127.0.0.1`；运行 `catchat status` 与 `catchat doctor` 检查端口是否监听。
- **修改 `SOUL.md` 或 `AGENT.md` 后感觉没生效**：当前会话的前缀提示在轮次内保持稳定，发一次 `/compact` 或等待自动压缩后就会加载最新人设。
- **修改 `bots.yaml` 里的模型或社交参数没生效**：检查 `bots/_runtime_overrides.json` 是否存在 App 内保存过的热覆盖；建议优先在 App 内直接调整。
- **世界状态开了但没弹出「📍 现场」群**：运行 `catchat world inspect` 检查三件事：① 总开关已开启；② 你和至少一位伙伴都处于同一个 **`visibility=open` 且 `scope=local`** 的地点且均为 `present`（赶路中需等倒计时结束自动到场）；③ 客户端是 `feat/world-state-engine` 配套版本。
