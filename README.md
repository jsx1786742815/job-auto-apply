# job-auto-apply

**中文** | [English](README.en.md)

BOSS 直聘自动投递工具（通用版）。通过 CDP 控制本机隔离的 Chrome，完成
「关键词搜索 → 过滤 → 评分 → 投递默认招呼语」全流程。

**通用版的核心**：城市、关键词、薪资门槛、评分词表、外包黑名单全部在 `config.json`，
**换行业只改配置，不用改代码**。默认配置是「数据开发 · 北京」，仅作示例。

> v1.0.0 · 2026-12

## 特性

| 能力 | 说明 |
|---|---|
| **配置驱动** | 改 `config.json` 切城市/行业/薪资，零代码改动 |
| CDP 控制 | 复用本机隔离 Chrome 的真实登录态，不影响日常浏览器 |
| 接口式发现 | 调 `/wapi/zpgeek/search/joblist.json`，能拿到明文薪资、在线状态、猎头标记 |
| 详情页直投 | 打开 `/job_detail/<id>.html`，校验标题后点沟通按钮 |
| 边采边投 | 采完一个词就投它的岗位，中途被打断已投出的不丢 |
| 十道过滤 | 噪音/猎头/黑名单/实习校招/现场面试/外包驻场/薪资/去重/评分/职能 |
| 外包识别 | 三重判定：公司黑名单 + 岗位名关键词 + **岗位标题挂甲方名** |
| 防封号 | 单轮上限可配、长尾随机间隔、拟人滚动、连续失败熔断 |
| 风控保护 | `code:37` 立即终止整轮，不重试不绕行 |
| SQLite 去重 | `data/applications.db`，30 天内不重复投 |
| 投递报告 | `scripts/boss_report.py` |

## 环境

| 平台 | 支持情况 | 说明 |
|---|---|---|
| **Windows 10 / 11** | ✅ **已实测** | 自动探测 `%ProgramFiles%`、`%LOCALAPPDATA%` 下的 chrome.exe |
| **macOS** | ⚠️ 代码已支持，未实测 | 探测 `/Applications/Google Chrome.app/...`，profile 在 `~/Library/Application Support/Google/Chrome/UserData-CDP` |
| **Linux** | ⚠️ 代码已支持，未实测 | 探测 `google-chrome` / `chromium` / snap，profile 在 `~/.config/google-chrome/UserData-CDP` |

- **Python 3.11+**
- **Chrome / Chromium / Edge**（三选一，脚本会自动找）
- 依赖只有 `websocket-client` 一个包

```bash
pip install -r requirements.txt
```

## 快速开始

```bash
# 1. 启动隔离的 CDP Chrome（端口 9223）
python scripts/start_cdp_v2.py

# 2. 在弹出的窗口扫码登录 zhipin.com（只需一次）
python tools/wait_login.py --timeout 1800

# 3. 试跑：只筛选不投递，检查筛出来的岗对不对
python scripts/boss_auto_apply_cdp.py --dry

# 4. 正式投递
python scripts/boss_auto_apply_cdp.py

# 5. 看投递记录
python scripts/boss_report.py
```

**务必先跑 `--dry`**。它会打印每个岗位的「分数 / 可投 / 被拦原因」，
你能一眼看出配置调得对不对，比投出去再后悔强。

## 配置：config.json

打开根目录的 `config.json`，按你的情况改。字段详解见 `SKILL.md` 第二节。

最小改动示例——只改这三处就能换赛道：

```jsonc
{
  "search": {
    "city_code": "020000",              // 上海
    "keywords": ["销售代表", "大客户销售"]  // 搜索词
  },
  "salary": {
    "min_top_k": 12,                    // 上沿须高于 12K
    "floor_k": 8                        // 起薪不低于 8K
  },
  "score": {
    "strong": ["客户", "业绩", "渠道"],    // 你的岗位核心词
    "weak": ["销售", "提成"],
    "negative": ["实习", "无经验", "开发"]
  }
}
```

**城市编码**：北京 `101010100`、上海 `020000`、广州 `050200`、深圳 `040000`、
杭州 `080200`、成都 `280100`、武汉 `180200`、南京 `060000`、西安 `200200`。

## 评分怎么算

```
基础分 45
+ 命中 strong 任一          → +15（只加一次）
+ 命中 weak 每个            → +3
- 命中 negative 每个        → -10
低于 threshold（默认 50）不投
```

所以「数据开发」这种命中强匹配的能到 60~63 分通过，
「销售经理」会因 negative 里的「销售」被打到 35 分拦掉。
**换行业的关键就是把 strong 换成你目标岗位的高频词。**

## 外包/驻场识别

三道判定（`outsource.enabled = true` 时生效）：

1. **公司黑名单**：公司名命中 `outsource.companies` 任一
2. **岗位名关键词**：出现「外包/驻场/外派/派遣/劳务」等
3. **甲方名称反向检测**：岗位标题出现 `fin_clients` 里的机构名（工银瑞信、申万、华夏、金租…），
   但**公司名不含它** → 判定为驻场岗

第 3 条专门抓「赢胜数科 · 数据开发（工银瑞信）」这类伪装，
公司名和岗位名都干净，只有括号里写了甲方。

想连外包一起投，把 `enabled` 改成 `false`。

## 数据与隐私

- 所有数据只存在本地：`data/applications.db`（投递记录）、Chrome profile（登录态）
- **不上传任何信息到第三方**
- **分享给别人前，务必删除 `data/` 目录**——里面是你的完整投递历史

## 常见问题

**Q：dry run 报「接口健康检查未通过」？**
A：两种可能：① 没登录（页面右上角显示「登录/注册」）；② 触发了风控降级。
先确认登录态，再等几小时重试。

**Q：投递时提示端口 9223 不通？**
A：重跑 `python scripts/start_cdp_v2.py`。若提示 `UserData-CDP` 残留进程，用 `--restart`。

**Q：想换城市但不知道 city_code？**
A：在网页版 BOSS 直聘切到目标城市，看 URL 里 `city=` 后面的数字。

## 免责

仅供学习与个人求职使用。请遵守 BOSS 直聘用户协议，控制投递频率，不要用于商业采集。
