---
name: job-auto-apply
description: 通过本机 Chrome CDP 在 BOSS直聘 自动采集岗位、按匹配度评分并投递。通用版——改 config.json 即可切换行业/城市/薪资门槛/评分词表，无需改代码。适用于任何行业的求职自动化。
metadata:
  version: "1.0.0"
  short-description: "通用版 BOSS直聘自动投递（配置驱动，可换行业）"
---

# job-auto-apply

通过 Chrome DevTools Protocol 控制本机隔离的 Chrome 实例，自动完成
「关键词搜索 → 岗位过滤 → 匹配度评分 → 投递默认招呼语」全流程。

**核心设计**：城市、关键词、薪资门槛、评分词表、外包黑名单全部在 `config.json`，
**换行业只改配置，不动代码**。

## 一、快速开始

```bash
# 1. 安装依赖（首次）
pip install -r requirements.txt

# 2. 启动隔离的 CDP Chrome（端口 9223，不影响你日常用的 Chrome）
python scripts/start_cdp_v2.py

# 3. 在弹出的窗口里扫码登录 zhipin.com（只需一次，cookie 会保存）
python tools/wait_login.py --timeout 1800

# 4. 先试跑：只筛选不投递，确认筛出来的岗对不对
python scripts/boss_auto_apply_cdp.py --dry

# 5. 确认无误后正式投递
python scripts/boss_auto_apply_cdp.py

# 6. 查看投递记录
python scripts/boss_report.py
```

`scripts/boss_auto_apply_cdp.py` 是唯一投递入口。

## 二、配置（config.json）

打开 skill 根目录的 `config.json`，按你的情况改。**改完下次运行自动生效。**

| 段 | 字段 | 说明 |
|---|---|---|
| `search` | `city_code` | 城市编码。北京 `101010100`、上海 `020000`、广州 `050200`、深圳 `040000`、杭州 `080200`、成都 `280100` |
| `search` | `keywords` | 搜索词，越靠前优先级越高，建议 8~15 个 |
| `search` | `max_pages` | 每个词翻几页（1 页 30 条） |
| `salary` | `min_top_k` | **区间上沿**须高于此值（`15-20K` 上沿 20 通过；`12-15K` 上沿 15 被拒） |
| `salary` | `floor_k` | **起薪下限**，低于此值拒；设 `0` 表示不启用 |
| `salary` | `max_bottom_k` | 区间下沿高于此值拒（挡掉资深/专家岗） |
| `score` | `strong` | 岗位核心词，命中任一加 `strong_bonus`（只加一次） |
| `score` | `weak` | 次要词，每命中一个加 `weak_bonus` |
| `score` | `negative` | 排除词，命中扣 `negative_penalty` |
| `score` | `threshold` | 低于此分不投 |
| `outsource` | `enabled` | `true` 不投外包/驻场；`false` 则外包也投 |
| `outsource` | `companies` | 公司名关键词，命中即判外包 |
| `outsource` | `fin_clients` | 甲方机构名：岗位标题出现它、公司却不是它 → 驻场岗 |
| `run` | `max_apply_per_run` | 单轮最多投几个 |

配置文件缺失或某字段缺失时，自动回落到内置默认（数据开发方向）。

## 三、换行业怎么改

只改 `score` 的三组词和 `search.keywords`，其他不用动。

**换成销售岗：**
```json
"search": { "keywords": ["销售代表", "大客户销售", "渠道销售"] },
"score": {
  "strong": ["客户", "业绩", "渠道", "大客户", "签单", "回款"],
  "weak": ["销售", "提成", "区域"],
  "negative": ["实习", "无经验", "开发", "工程师", "测试"]
}
```

**换成 UI 设计岗：**
```json
"score": {
  "strong": ["ui", "交互", "视觉", "figma", "sketch", "设计规范"],
  "weak": ["设计", "原型", "动效"],
  "negative": ["实习", "应届", "开发", "销售"]
}
```

改完建议先跑 `--dry`，看输出的 `分数` 和 `可投/被拦原因` 是否符合预期，再正式投。

## 四、工作流程

**发现层**：调用 `/wapi/zpgeek/search/joblist.json` 接口采集，不依赖搜索页 DOM。
**投递层**：直接打开 `/job_detail/<encryptJobId>.html`，校验标题后点 `a.btn-startchat`。
**边采边投**：采完一个关键词就立刻投它的岗位，中途被风控打断已投出的不会丢。
**去重**：`data/applications.db` 记录 30 天内投过的岗位，不重复投。**不要删除这个数据库。**
**招呼语**：只发平台默认招呼语，不自定义文案。

**固定过滤链**（顺序执行，任一命中即跳过）：

1. 职位名/公司名为空
2. 公司名为「BOSS直聘」本身
3. `goldHunter` 猎头岗
4. 永久黑名单公司
5. 猎头文本、实习、校招、按天计薪、现场面试
6. 外包/驻场判定（`outsource.enabled` 为 true 时生效）
7. 薪资解析失败、上沿不足、起薪过低、下沿过高
8. 30 天内已投
9. 评分低于阈值
10. 纯非技术职能、销售话术岗

## 五、登录与健康检查

**不要用 `document.cookie` 判断登录**——登录凭证是 HttpOnly，前端 JS 读不到，会误判为未登录。

`preflight()` 做功能探测：从 zhipin.com 页面上下文请求 `joblist.json`，要求 `code=0`、返回岗位数 > 0、且**至少部分岗位带薪资字段**。若返回岗位但薪资全空，说明登录态失效或被风控降级，**立即停止本轮，不要硬投**。

人工登录用 `tools/wait_login.py`：读取 HttpOnly cookie 做基线 → 轮询对比 → 值被刷新即登录生效 → 主动 `Browser.close` 让 Chrome 把 cookie 写盘（避免强杀导致 cookie 丢失）。

**禁止**高频 fetch 轮询探测登录态，会把 `code_35` 顶成 `code_37`。

## 六、风控红线

接口返回 `code:37 您的环境存在异常` 或明确安全错误时：

- 立即抛出 `RiskControlError`，结束整轮
- **不重载、不重试、不换关键词绕过**
- 等环境恢复（通常几小时）后再跑

遇验证码页（`/passport/zp/verify.html`）同样立即停止，需人工过验证。

已内置拟人化节奏：长尾延迟（多数 2~4.5 秒，偶尔 6~14 秒或 20~45 秒）、导航后模拟滚动、每 4 个词长停顿、投递间隔随机。**不要把这些改成等距轮询**，那是机器指纹。

## 七、CDP 注意事项

- 端口 **9223**，使用独立 profile `UserData-CDP`，与你日常 Chrome 完全隔离，不会影响正在浏览的页面。
- 若宿主环境注入了 `HTTP_PROXY`，发往 `127.0.0.1:9223` 的请求会被代理劫持导致 502。脚本已在进程内清除代理变量并设置 `NO_PROXY`。
- 端口不通时先重跑 `start_cdp_v2.py`；只有确认残留进程属于 `UserData-CDP` 才用 `--restart`。
- `start_cdp_v2.py` 默认**不会**结束任何非本实例的 Chrome 进程。

### 跨平台

`start_cdp_v2.py` 已做平台适配，三个平台都支持（Windows 已实测，macOS/Linux 代码已处理好但未实测）：

| 项目 | Windows | macOS | Linux |
|---|---|---|---|
| Chrome 探测 | `%ProgramFiles%` / `%LOCALAPPDATA%` | `/Applications/Google Chrome.app/...` | `google-chrome` / `chromium` / snap |
| Profile 目录 | `%LOCALAPPDATA%\Google\Chrome\UserData-CDP` | `~/Library/Application Support/Google/Chrome/UserData-CDP` | `~/.config/google-chrome/UserData-CDP` |
| 进程检测 | PowerShell + CIM | `ps -axo pid,command` | 同 macOS |
| 结束进程 | `Stop-Process` | `kill -9` | 同 macOS |

无第三方依赖（只用标准库 + `websocket-client`）。若目标机器 Chrome 装在非标准位置，改 `_find_chrome()` 的候选列表即可。

## 八、数据与隐私

- 所有数据只存本地：`data/applications.db`（投递记录）、Chrome profile 里的登录态。
- 不上传任何信息到第三方。
- 分享这个 skill 给别人时，**务必删除 `data/` 目录**（含你的投递历史）。

仅供学习与个人求职使用，请遵守目标平台的用户协议。
