# job-auto-apply

An automated job-application tool for **BOSS直聘 (zhipin.com)**, driven by Chrome DevTools Protocol.

**The point of this "generic" edition**: all business parameters — city, search keywords, salary thresholds, scoring word lists, outsource blocklist — live in `config.json`. **Switch industries by editing config, not code.** The default configuration targets *Data Engineer / Beijing* purely as an example.

> v1.0.0 · 2026-12

[中文文档](README.md)

## Features

| Capability | Description |
|---|---|
| **Config-driven** | Change city / industry / salary in `config.json`, zero code changes |
| CDP-controlled | Reuses a real logged-in Chrome session in an isolated profile — your daily browser is untouched |
| API-based discovery | Calls `/wapi/zpgeek/search/joblist.json` to get plain-text salaries, online status, headhunter flags |
| Direct detail-page apply | Opens `/job_detail/<id>.html`, verifies the job title, then clicks the chat button |
| Streaming apply | Applies to each keyword's results as soon as that keyword is collected; interruptions don't lose progress |
| Ten-stage filter | Noise / headhunter / blocklist / intern / on-site interview / outsource / salary / dedupe / score / role-type |
| Outsource detection | Three-way check: company blocklist + job-title keywords + **client-name-in-title heuristic** |
| Anti-ban | Configurable per-run cap, long-tail random delays, simulated scrolling, circuit breaker |
| Risk-control aware | Stops the whole run immediately on `code:37`, no retries, no workarounds |
| SQLite dedupe | `data/applications.db`, never re-applies within 30 days |
| Report | `scripts/boss_report.py` |

## Requirements

| Platform | Status | Notes |
|---|---|---|
| **Windows 10 / 11** | ✅ **Tested** | Auto-detects chrome.exe under `%ProgramFiles%` / `%LOCALAPPDATA%` |
| **macOS** | ⚠️ Code support, untested | Detects `/Applications/Google Chrome.app/...`; profile at `~/Library/Application Support/Google/Chrome/UserData-CDP` |
| **Linux** | ⚠️ Code support, untested | Detects `google-chrome` / `chromium` / snap; profile at `~/.config/google-chrome/UserData-CDP` |

- **Python 3.11+**
- **Chrome / Chromium / Edge** (auto-detected)
- Only one third-party dependency: `websocket-client`

```bash
pip install -r requirements.txt
```

## Quick Start

```bash
# 1. Launch the isolated CDP Chrome (port 9223)
python scripts/start_cdp_v2.py

# 2. Scan the QR code in the opened window to log in (once only)
python tools/wait_login.py --timeout 1800

# 3. Dry run — filter only, nothing is sent
python scripts/boss_auto_apply_cdp.py --dry

# 4. Apply for real
python scripts/boss_auto_apply_cdp.py

# 5. View application history
python scripts/boss_report.py
```

**Always run `--dry` first.** It prints each job's `score / passed / rejection reason`, so you can verify your config before anything is actually sent.

## Configuration

Edit `config.json` in the repo root. Full field reference is in [SKILL.md](SKILL.md) §2.

Minimal change — swap the track entirely with three edits:

```jsonc
{
  "search": {
    "city_code": "020000",                    // Shanghai
    "keywords": ["Sales Representative", "Key Account Sales"]
  },
  "salary": {
    "min_top_k": 12,                          // upper bound must exceed 12K
    "floor_k": 8                              // starting salary at least 8K
  },
  "score": {
    "strong": ["client", "revenue", "channel"],   // your target role's core words
    "weak": ["sales", "commission"],
    "negative": ["intern", "no experience", "developer"]
  }
}
```

**City codes**: Beijing `101010100` · Shanghai `020000` · Guangzhou `050200` · Shenzhen `040000` · Hangzhou `080200` · Chengdu `280100` · Wuhan `180200` · Nanjing `060000` · Xi'an `200200`

## How scoring works

```
base 45
+ any strong word matched        → +15 (only once)
+ each weak word matched         → +3
- each negative word matched     → -10
below threshold (default 50)     → skipped
```

A "Data Engineer" title hits a strong word and reaches 60–63 (passed).
A "Sales Manager" title hits `negative: sales` and drops to 35 (blocked).
**Switching industries = replacing `strong` with your target role's high-frequency terms.**

## Outsource detection

Three checks (active when `outsource.enabled = true`):

1. **Company blocklist** — company name matches any entry in `outsource.companies`
2. **Job-title keywords** — contains 外包/驻场/外派/派遣/劳务 (outsourcing / on-site / dispatch)
3. **Client-name heuristic** — job title contains a client institution name from `fin_clients`
   (e.g. 工银瑞信, 申万, 华夏, 金租) **but the company name does not** → treated as an on-site gig

Check #3 specifically catches listings like *"WinSheng Digital · Data Developer (ICBC Credit Suisse)"* — clean company name, clean job title, client buried in parentheses.

Set `enabled: false` to apply to outsourced roles as well.

## Data & Privacy

- Everything stays local: `data/applications.db` (application history) and the Chrome profile (login state)
- **Nothing is uploaded to any third party**
- **Delete `data/` before sharing this skill** — it contains your full application history

## FAQ

**Q: Dry run reports "interface health check failed"?**
A: Two possibilities: ① not logged in (top-right shows "登录/注册"); ② risk-control downgrade. Verify login first, then retry after a few hours.

**Q: Port 9223 unreachable?**
A: Re-run `python scripts/start_cdp_v2.py`. If it reports a leftover `UserData-CDP` process, use `--restart`.

**Q: How do I find a city code?**
A: Switch to the target city on zhipin.com, then look at the number after `city=` in the URL.

## Disclaimer

For personal job-seeking and learning purposes only. Respect the platform's Terms of Service, keep the request rate low, and do not use it for commercial data collection.

## License

[MIT](LICENSE)
