# AGENTS.md — 给 AI 编码助手的项目说明

BOSS 直聘自动投递工具（通用版 v1.0.0）。唯一投递入口是 `scripts/boss_auto_apply_cdp.py`。

**设计原则**：所有业务参数在 `config.json`，代码只读配置。改需求优先改配置，不要改逻辑。

## 项目结构

```text
job-auto-apply/
├── SKILL.md              # 给 AI 的执行说明（先读这个）
├── README.md             # 给人看的使用文档
├── config.json           # ★ 所有可配置项（城市/关键词/薪资/评分/外包）
├── requirements.txt
├── data/applications.db  # 投递记录（30 天去重，禁止删除）
├── references/
│   └── cdp_troubleshooting.md
├── scripts/
│   ├── boss_auto_apply_cdp.py   # 唯一投递入口
│   ├── start_cdp_v2.py          # 启动 CDP Chrome
│   ├── boss_report.py           # 投递记录报告
│   └── cdp_utils.py
├── tools/wait_login.py   # 交互式登录确认
└── tests/
```

## 标准操作流程

### 1. 安装依赖
```bash
python -m pip install -r requirements.txt
```
要求 Python 3.11+。

### 2. 启动或复用 CDP Chrome
```bash
python scripts/start_cdp_v2.py
```
- 端口 `9223` 已开放时直接复用
- 默认**不结束任何 Chrome**
- `UserData-CDP` 残留且端口未开放时，提示用户手动关闭该窗口
- 只有显式 `--restart` 才结束命令行含 `UserData-CDP` 的进程

### 3. 登录
```bash
python tools/wait_login.py --timeout 1800
```

### 4. 先做 dry run（必须）
```bash
python scripts/boss_auto_apply_cdp.py --dry
```
`--dry` 不点击投递。要求用户确认输出的筛选结果合理后，才进下一步。

### 5. 正式投递
```bash
python scripts/boss_auto_apply_cdp.py
```
仅在用户明确要求、且确认当天尚未执行过一轮时运行。

### 6. 查看报告
```bash
python scripts/boss_report.py
```

## 红线

1. **单轮上限来自 `config.run.max_apply_per_run`（默认 50）**。平台每日主动沟通上限约 150，建议每天 2 轮、批间隔 ≥1 小时。运行前先核实当天数据库记录。
2. 出现 `code:37 您的环境存在异常` 或安全错误时**立即终止整轮**，不重载、不重试、不换关键词绕过。
3. **严禁删除或清空 `data/applications.db`**，30 天去重依赖它。
4. **改需求先改 `config.json`**，不要直接改关键词池/黑名单/评分逻辑；除非用户明确要求改代码。
5. 不要强制结束 Chrome 进程。
6. 不要在 shell 注入 `HTTP_PROXY`/`HTTPS_PROXY` 后运行；脚本已自行清理代理变量。
7. 不要为了验证而执行正式投递，最多跑 `--dry`。

## 关键实现

- `get_ws_url()` 优先选 `zhipin.com` 页面
- `ensure_zhipin_page()` 在 preflight 前把 CDP 页面放到 BOSS 域名下
- `preflight()` 做功能探测（请求 joblist.json 看是否返回带薪资的岗位），**不检查前端 cookie**
- `collect_all()` 调 `joblist.json`，`code:37` 抛 `RiskControlError`
- `apply_via_detail()` 打开详情页，校验职位标题后点 `a.btn-startchat`
- `load_config()` 读 `config.json` 并与内置默认浅合并，缺字段自动回落
- `score_job()` / `is_outsource()` 的词表全部从 `CFG` 取，行业无关

## 验证

```bash
python -m py_compile scripts/*.py
python -m unittest discover -s tests -v
```
