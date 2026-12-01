# -*- coding: utf-8 -*-
"""
BOSS直聘 自动投递脚本 · 通用版 v1.0.0
=================================================================
所有业务参数在 config.json（城市 / 关键词 / 薪资门槛 / 评分词表 / 外包黑名单），
脚本只读配置 —— 换行业改配置，不用改代码。

运行顺序（详见 README.md）：
  1. python scripts/start_cdp_v2.py                 启动隔离 Chrome（端口 9223）
  2. python tools/wait_login.py                     扫码登录（只需一次）
  3. python scripts/boss_auto_apply_cdp.py --dry    先试跑，确认筛选结果合理
  4. python scripts/boss_auto_apply_cdp.py          正式投递

技术要点：
  - 发现层走 /wapi/zpgeek/search/joblist.json 接口，不依赖 DOM（规避 SPA 渲染时机问题）
  - 投递层直接打开 /job_detail/<encryptJobId>.html，校验职位标题后点 a.btn-startchat
  - 遇 code:37 风控立即抛 RiskControlError 终止整轮，不重试、不换词绕过
  - 内置拟人化节奏：长尾随机延迟 + 导航后模拟滚动 + 词间长停顿
  - 过滤链十道闸：噪音/猎头/黑名单/实习校招/现场面试/外包驻场/薪资/去重/评分/职能
"""
import websocket
import json
import time
import urllib.request
import urllib.parse
import sqlite3
import os
import re
import random
from datetime import datetime, timedelta

from cdp_utils import build_search_url, ensure_zhipin_page, pick_cdp_page

# ------------------------------------------------------------------
# 本机 shell 注入了 HTTP_PROXY/HTTPS_PROXY=http://127.0.0.1:50341。
# urllib 会把发往 127.0.0.1:9223（Chrome 调试端口）的请求也丢给该代理
# -> HTTP 502 Bad Gateway；websocket-client 握手同样会被代理劫持。
# 本脚本只需访问本地 CDP，不需要任何代理 —— 进程内直接清空。
for _pv in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy',
            'ALL_PROXY', 'all_proxy'):
    os.environ.pop(_pv, None)
os.environ['NO_PROXY'] = os.environ['no_proxy'] = '127.0.0.1,localhost,::1'

FONT_MAP = {'\ue031': '0', '\ue032': '1', '\ue033': '2', '\ue034': '3', '\ue035': '4', '\ue036': '5', '\ue037': '6', '\ue038': '7', '\ue039': '8', '\ue03a': '9'}


# ==================== 用户配置（config.json） ====================
# 改 config.json 即可切换行业/城市/薪资，无需改代码。
# 文件缺失或字段缺失时，回落到下面这份「数据开发·北京」默认值。
_SKILL_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(_SKILL_ROOT, 'config.json')

_DEFAULT_CFG = {
    'profile': {'target_role': '数据开发工程师'},
    'search': {
        'city_code': '101010100', 'city_name': '北京',
        'keywords': ['数据开发', '数据仓库', 'ETL', 'BI开发', '数据分析', '大数据',
                     '数仓', '报表开发', '帆软', '监管报送', '银行数据', '信贷数据'],
        'max_pages': 3,
    },
    'salary': {'min_top_k': 16, 'floor_k': 13, 'max_bottom_k': 35},
    'score': {
        'base': 45, 'threshold': 50,
        'strong': ['spark', 'hive', 'flink', 'hadoop', '数仓', '数据仓库', '数据开发',
                   '大数据', 'etl', '数据建模', 'bi', 'scala', '实时', '离线',
                   'dwd', 'dws', 'ods', 'kafka', 'flume', 'sqoop', 'datax',
                   '监管报送', '数据治理', '报表', '帆软', 'finebi', 'smartbi',
                   '银行', '信贷', '风控', '高斯', 'gauss', '监管', '报送', '数据分析'],
        'strong_bonus': 15,
        'weak': ['数据', 'python', 'sql', '可视化', '金融', '保险', 'etl', '数仓', '报表', '银行'],
        'weak_bonus': 3,
        'negative': ['实习', '应届', '无经验', '销售', '客服', '测试', '前端', '售前',
                     '解决方案', '实施', '顾问', '产品', '运营', '讲师',
                     'c#', '.net', 'ios', 'android', 'php', 'golang', 'c++', '小程序', '游戏开发'],
        'negative_penalty': -10,
    },
    'outsource': {'enabled': True},
    'run': {'max_apply_per_run': 50, 'score_threshold': 50},
}


def load_config():
    """读取 config.json 并与默认值合并（浅合并，缺字段自动回落）。"""
    cfg = {}
    for k, v in _DEFAULT_CFG.items():
        cfg[k] = dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v
    if not os.path.exists(CONFIG_PATH):
        return cfg
    try:
        with open(CONFIG_PATH, encoding='utf-8') as f:
            user = json.load(f)
    except Exception as e:
        print(f"[config] 读取 {CONFIG_PATH} 失败，使用内置默认：{e}")
        return cfg
    for k, v in user.items():
        if str(k).startswith('_'):
            continue
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            cfg[k].update({kk: vv for kk, vv in v.items() if not str(kk).startswith('_')})
        elif v not in (None, ''):
            cfg[k] = v
    return cfg


CFG = load_config()


# v22.2.5 拟人化参数
HUMAN_BATCH = 4          # 每处理多少个关键词插入一次长停顿


def human_delay(fast=(2.0, 4.5), slow=(6.0, 14.0), away=(20.0, 45.0),
                p_fast=0.70, p_slow=0.92):
    """拟人化停顿：返回操作之间的等待秒数。

    刻意做成非等距的长尾分布 —— 约 70% 快速操作、22% 停下来看内容、
    8% 短暂离开（接水/接电话）。等距轮询是最典型的机器特征，
    长尾节奏才接近真人。
    """
    r = random.random()
    if r < p_fast:
        return random.uniform(*fast)
    if r < p_slow:
        return random.uniform(*slow)
    return random.uniform(*away)


def human_scroll(cdp, times=None):
    """在页面上模拟 1~2 次真人滚动（纯页面交互，不产生接口请求）。

    拟人动作属于"锦上添花"，失败不应中断采集，故整体容错。
    """
    try:
        for _ in range(times or random.randint(1, 2)):
            cdp.send("Input.dispatchMouseEvent", {
                "type": "mouseWheel",
                "x": random.randint(320, 900),
                "y": random.randint(200, 620),
                "deltaX": 0,
                "deltaY": random.randint(320, 900),
            })
            time.sleep(random.uniform(0.4, 1.3))
    except Exception:
        pass


class RiskControlError(RuntimeError):
    """BOSS 已明确返回风控信号，必须立即结束当前整轮。"""


def decode_font(text):
    if not text: return text
    for enc, digit in FONT_MAP.items(): text = text.replace(enc, digit)
    return text

def get_ws_url():
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request('http://127.0.0.1:9223/json/list')
    with opener.open(req, timeout=5) as resp:
        pages = json.loads(resp.read().decode())
    page = pick_cdp_page(pages)
    if not page:
        raise RuntimeError('Chrome CDP 没有可用页面')
    return page['webSocketDebuggerUrl']

class CDP:
    def __init__(self, url):
        self.url = url
        self.ws = None
        self.mid = 0
        self.connect()

    def connect(self):
        for attempt in range(3):
            try:
                self.ws = websocket.create_connection(
                    self.url, timeout=20,
                    http_proxy_host=None,
                    http_no_proxy=['127.0.0.1', 'localhost', '::1'])
                return True
            except:
                time.sleep(1)
        return False

    def send(self, method, params=None):
        for attempt in range(3):
            try:
                self.mid += 1
                msg = {"id": self.mid, "method": method}
                if params: msg["params"] = params
                self.ws.send(json.dumps(msg))
                deadline = time.time() + 20
                while time.time() < deadline:
                    resp = json.loads(self.ws.recv())
                    if resp.get("id") == self.mid:
                        return resp
                return None
            except:
                print(f"    [CDP retry {attempt+1}]")
                time.sleep(1)
                try: self.ws.close()
                except: pass
                self.connect()
        return None

    def eval(self, expr, await_promise=False):
        params = {"expression": expr, "returnByValue": True}
        if await_promise:
            params["awaitPromise"] = True
        r = self.send("Runtime.evaluate", params)
        if r and "result" in r:
            return r["result"].get("result", {}).get("value")
        return None

def init_db():
    db_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'data')
    os.makedirs(db_dir, exist_ok=True)
    db = os.path.join(db_dir, 'applications.db')
    conn = sqlite3.connect(db)
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS applications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id TEXT, company TEXT, position TEXT, salary TEXT,
        apply_date TEXT DEFAULT (date('now')),
        score INTEGER DEFAULT 0, greeting TEXT, UNIQUE(job_id, company))''')
    cols = [r[1] for r in c.execute("PRAGMA table_info(applications)")]
    if 'greeting' not in cols:
        c.execute("ALTER TABLE applications ADD COLUMN greeting TEXT")
    conn.commit()
    return conn

# ============ v22.2 外包放宽（2026-09-11 用户指令：外包也投）============
# True  = 外包/驻场/外派岗位正常投递（外包大厂名单放行，评分不再扣外包分）
# False = 恢复旧行为（外包大厂名单 + is_outsource 关键词 + 评分扣分 三道闸全开）
# 可用环境变量 BOSS_OUTSOURCE 临时覆盖：BOSS_OUTSOURCE=0 → 本轮不投外包（不改代码切轮次）
# 默认值跟随 config.json 的 outsource.enabled：
#   enabled=true（不投外包）→ 默认 '0'；enabled=false（投外包）→ 默认 '1'
# 显式设置环境变量 BOSS_OUTSOURCE=0/1 可临时覆盖配置，不改文件切轮次。
APPLY_OUTSOURCING = os.environ.get(
    'BOSS_OUTSOURCE',
    '0' if CFG['outsource'].get('enabled', True) else '1',
).strip() not in ('0', 'false', 'False', 'no')

# 永久黑名单：垃圾公司，无论外包是否放宽都不投
BLACKLIST_ALWAYS = [
    '一票通','壹票通','深圳壹票通科技有限公司','博胜峰','绿源数据','京汇信诚',
]
# 外包/人力服务商名单：APPLY_OUTSOURCING=False 时拦截，True 时放行
BLACKLIST_OUTSOURCE = [
    '中软国际','软通动力','科锐国际','文思海辉','东软','博彦','法本','京北方',
    '宇信科技','长亮科技','先进数通','天阳科技','高伟达','润和软件','四方精创',
    '新致软件','赢时胜','金证','人瑞','深圳法本','慧博云通','汉得','佰钧成',
    '海天瑞声','中电金信','智蓝','仕邦','德科信息','汇通','中科软','神州信息',
    '浪潮云','易宝','护航科技','信雅达','恒生聚源','同方知网','世纪互联',
    '天玑科技','太极计算机','南天信息','银信科技','荣科科技','亚信','东华软件',
    '汉克时代','迈特望','柯莱特','捷科智诚','亿达','纬致','同方鼎欣','拓保','微创软件',
    '青蓝致远','上海思芮','数易云服','源石数据','深德科','遥和慕','启天电子','汉硕信息',
    '天津融信服','兴岩','安硕联行','恒格','行所志','卓望','瞬联','中科创达','软通','瞬博',
]
# 外包/驻场拦截名单（由 JD 正文反查得出，正文含 驻场/外派/客户现场 的公司）：
#   由 1449 条 JD 正文反查得出（正文含 驻场/外派/派遣/客户现场/甲方现场/驻点）
OUTSOURCE_BY_JD = [
    '东方国信', '中证数智', '云徙科技', '亿信华辰', '北京华胜天成', '北京塔诺信息科技',
    '北京宇拓智源科技', '北京新能和', '北京积木', '北京语义智能软件', '北京集智源科技',
    '华宇软件', '华成航泰', '华晟经世', '嘉为科技', '基调听云', '大连六六科技有限公司',
    '天谋科技有限公司', '宏远贵德', '山东浪潮数字服务', '广立微', '微创网络', '悦智人工智能',
    '悦点', '招商金科', '捷报金峰', '数翊科技', '智创恒安', '智现未来', '正元智晟', '正己律所',
    '武汉恒生数智', '永洪科技', '浪潮通用软件有限公司', '海南科信智能科技', '海致星图',
    '瑞友慧智', '用友网络', '电建北勘院河南分公司', '盈天地', '盟浪', '睿智合创', '码城科技',
    '神州新桥', '荣茂竹华', '证睿医疗', '辽阔信息', '重庆软维科技有限公司',
    '合肥景彦', '赢胜数科', '江苏红网', '天津环翊', '北京迪威特', '随创信息',
]
# 甲方金融机构名：岗位标题里出现、但公司名不含它 → 典型外包/驻场
FIN_CLIENTS = [
    '工银瑞信', '工银', '建信', '农银', '中银', '交银', '招银', '信达', '申万', '国泰君安',
    '中信建投', '中金', '广发', '海通', '华泰', '招商证券', '平安', '人保', '国寿', '泰康',
    '太平', '新华', '华夏', '邮储', '工商银行', '建设银行', '农业银行', '中国银行',
    '交通银行', '招商银行', '民生银行', '兴业银行', '浦发银行', '光大银行', '北京银行',
    '国家开发银行', '农信', '农商行', '金租', '信托', '保险', '证券', '基金',
]
def is_blacklisted(co):
    if not co: return False
    if any(b in co for b in BLACKLIST_ALWAYS): return True
    if not APPLY_OUTSOURCING and any(b in co for b in BLACKLIST_OUTSOURCE): return True
    return False

def is_headhunter(co, po=''):
    return any(k in co+po for k in ['猎头','猎头顾问','人才经纪人','招聘顾问','HRBP','人力资源','招聘经理','招聘主管','招聘专员','人才服务','招聘'])

def is_internship(po, sal='', tags=None):
    text = (po or '') + (sal or '')
    # v22.1 补漏：0910 实投发现"大数据开发工程师-27届"(字节)/"27秋招数据研发工程师"(滴滴)
    # 混进来了 —— 接口 jobLabels 不含校招标签，而职位名里的"27届/秋招"没被旧词表覆盖。
    # 补入 届/秋招/春招/提前批/管培 等校招特征词。
    if any(k in text for k in ['实习','无经验','接受无经验','应届','可转正','校招','在校','在校生','在读','大四','研二','研三','日结','兼职','小时工',
                               '秋招','春招','提前批','管培','届']):
        return True
    if any(u in (sal or '') for u in ['元/天','元/小时','元/时','/天','/小时','/周']):
        return True
    if tags:
        for t in tags:
            if any(k in (t or '') for k in ['实习','无经验','接受无经验','应届','可转正','校招','在校','在校生','在读','兼职']):
                return True
            if any(u in (t or '') for u in ['元/天','元/小时','/天']):
                return True
    return False

OUTSOURCE_WORDS = ['外包','驻场','外派','派遣','劳务','人力','人力资源服务','技术服务外包','it外包','软件外包','众包']
OUTSOURCE_NEGATE_WORDS = ['非外包','不外包','非驻场','直签','正式编制','正式员工','自研']
ONSITE_WORDS = ['现场面试','线下面试']

def is_onsite_interview(po='', tags=None):
    if any(k in (po or '') for k in ONSITE_WORDS):
        return True
    if tags:
        for t in tags:
            if any(k in (t or '') for k in ONSITE_WORDS):
                return True
    return False

def is_outsource(co, po='', tags=None):
    """判断是否外包/驻场岗。

    规则来源 = config.json 的 outsource 段：
      enabled       false 时本函数恒返回 False（外包也投）
      companies     公司名关键词，命中即判定外包
      words         岗位名/公司名关键词（外包/驻场/外派/派遣…）
      negate_words  命中则判定为「非外包」，直接放行
      fin_clients   甲方机构名：岗位标题里出现它、公司名却不含它 → 典型驻场岗
    """
    oc = CFG.get('outsource') or {}
    # 本函数只回答"是不是外包岗"，是否拦截由调用处的 APPLY_OUTSOURCING 决定。
    # config 里关掉外包拦截时，直接判定为非外包。
    if not oc.get('enabled', True):
        return False

    companies = list(oc.get('companies') or [])
    words = list(oc.get('words') or OUTSOURCE_WORDS)
    negate = list(oc.get('negate_words') or OUTSOURCE_NEGATE_WORDS)
    fin_clients = list(oc.get('fin_clients') or [])

    # 内置外包大厂名单（中软/软通/法本这类名字里没有"外包"二字）
    if co and any(b in co for b in BLACKLIST_OUTSOURCE):
        return True
    # config 里的公司名单
    if co and any(b in co for b in companies):
        return True

    text = (co or '') + (po or '')
    if any(n in text for n in negate):
        return False
    # 岗位标题挂甲方名、公司名却不是它 → 驻场/外包
    if co and po and fin_clients:
        for c in fin_clients:
            if c in po and c not in co:
                return True
    if any(k in text for k in words):
        return True
    if tags:
        for t in tags:
            if any(n in t for n in negate):
                return False
            tl = t.strip()
            if any(k in tl for k in words):
                return True
    return False

def already_applied(conn, jid, co):
    c = conn.cursor()
    ago = (datetime.now() - timedelta(days=30)).strftime('%Y-%m-%d')
    c.execute("SELECT 1 FROM applications WHERE job_id=? AND company=? AND apply_date>?",(jid,co,ago))
    return c.fetchone() is not None

def record(conn, jid, co, pos, sal, score=0, greeting=''):
    c = conn.cursor()
    c.execute("INSERT OR REPLACE INTO applications(job_id,company,position,salary,apply_date,score,greeting) VALUES(?,?,?,?,?,?,?)",
              (jid,co,pos,sal,datetime.now().strftime('%Y-%m-%d'),score,greeting))
    conn.commit()

def parse_salary(s):
    """返回 (下限, 上限)，单位 K；解析不出返回 None。

    支持的写法（通用版补齐，覆盖非技术岗常见格式）：
      "15-25K" / "15-25K·13薪"        → (15, 25)
      "22000-40000元"                  → (22, 40)   数量级 >1000 视为元
      "1-2万" / "1.5-2.5万"            → (10, 20)   万 → ×10
      "20-35万/年" / "年薪20-35万"      → (17, 29)   年薪 → ÷12
      "面议"                            → None（随后被 NO_SALARY 拦）
    """
    if not s:
        return None
    text = s.replace(' ', '').replace('，', ',')
    # 支持小数：1.5-2.5万 → [1.5, 2.5]
    nums = [float(x) for x in re.findall(r'(\d+(?:\.\d+)?)', text)]
    if not nums:
        return None
    lo = nums[0]
    hi = nums[1] if len(nums) > 1 else nums[0]

    # 月薪绝对值写法：数量级 >1000 视为"元"
    if lo > 1000 or hi > 1000:
        return (int(round(lo / 1000)), int(round(hi / 1000)))

    # 万为单位（K 写法一般落在 1~200 之间，万字头要 ×10）
    if '万' in text:
        lo, hi = lo * 10, hi * 10
        # 年薪写法换算成月薪
        if '年' in text:
            lo, hi = lo / 12, hi / 12
    return (int(round(lo)), int(round(hi)))

def score_job(pos, sal, company=''):
    """岗位匹配度评分（0-100），低于 config 的 threshold 不投。

    词表与权重全部来自 config.json 的 score 段：
      换行业只需替换 strong / weak / negative 三组词，不用改代码。
      例：销售岗 strong 写 ['客户','业绩','渠道','大客户','KA']；
          UI 岗 strong 写 ['ui','交互','视觉','figma','sketch']。
    默认值为「数据开发」方向。
    """
    sc = CFG['score']
    score = int(sc.get('base', 45))
    text = ((pos or '') + ' ' + (sal or '') + ' ' + (company or '')).lower()

    strong_positive = sc.get('strong') or []
    strong_bonus = int(sc.get('strong_bonus', 15))
    weak_positive = sc.get('weak') or []
    weak_bonus = int(sc.get('weak_bonus', 3))
    negative = list(sc.get('negative') or [])
    penalty = int(sc.get('negative_penalty', -10))

    # 关闭「投外包」时，把外包/驻场词也计为负分
    if not APPLY_OUTSOURCING:
        negative = ['外包', '驻场', '派遣', '劳务'] + negative

    for kw in strong_positive:
        if kw and str(kw).lower() in text:
            score += strong_bonus
            break
    for kw in weak_positive:
        if kw and str(kw).lower() in text:
            score += weak_bonus
    for kw in negative:
        if kw and str(kw).lower() in text:
            score += penalty
    return max(0, min(100, score))

# ============ v22 发现层：joblist 接口 ============

def fetch_joblist(cdp, enc_kw, city_code, page, page_size=30):
    """返回 (jobs, err)
    jobs: [dict] 含 encryptJobId/jobName/brandName/salaryDesc/bossOnline/goldHunter/tags/skills/jobType
    err:  None 正常；'ratelimit' 风控；其它为错误串
    """
    js = f"""
    (async function() {{
        try {{
            var u = '/wapi/zpgeek/search/joblist.json?scene=1&query={enc_kw}&city={city_code}&page={page}&pageSize={page_size}';
            var r = await fetch(u, {{headers: {{'accept': 'application/json'}}, credentials: 'include'}});
            var j = await r.json();
            if (j.code !== 0) return JSON.stringify({{_err: 'code_' + j.code, _msg: j.message || ''}});
            var L = (j.zpData || {{}}).jobList || [];
            var out = [];
            for (var i = 0; i < L.length; i++) {{
                var x = L[i];
                var tags = [];
                try {{ tags = JSON.parse(x.jobLabels || '[]'); }} catch(e) {{}}
                var sk = [];
                try {{ sk = JSON.parse(x.skills || '[]'); }} catch(e) {{}}
                out.push({{
                    jobId: x.encryptJobId || '',
                    position: x.jobName || '',
                    company: x.brandName || '',
                    salary: x.salaryDesc || '',
                    bossOnline: (x.bossOnline === 'true' || x.bossOnline === true),
                    goldHunter: (x.goldHunter === '1' || x.goldHunter === 1),
                    tags: tags,
                    skills: sk,
                    jobType: String(x.jobType || ''),
                    proxyJob: String(x.proxyJob || ''),
                    brandIndustry: x.brandIndustry || '',
                    brandScale: x.brandScaleName || '',
                    area: (x.areaDistrict || '') + (x.businessDistrict || '')
                }});
            }}
            return JSON.stringify({{_ok: out}});
        }} catch(e) {{ return JSON.stringify({{_err: 'exception', _msg: String(e)}}); }}
    }})()
    """
    val = cdp.eval(js, await_promise=True)
    if not val:
        return [], 'empty_response'
    try:
        d = json.loads(val)
    except Exception:
        return [], 'bad_json'
    if '_err' in d:
        return [], d['_err'] + ':' + str(d.get('_msg', ''))[:60]
    return d.get('_ok', []), None

def iter_collect(cdp, keywords, city_code, max_pages):
    """逐词采集岗位，每采完一个词就 yield (关键词, 该词新增岗位列表)。

    v22.2.7 边采边投（0911 用户指令）：
      原先是"12 个词全采完 -> 统一排序 -> 统一投递"，导致
        ① 前 12 分钟一个都投不出去，进度完全不可见
        ② 中途被风控打断就整轮白跑（0911 实测发生过一次）
      改为生成器：调用方每拿到一个词就立刻过滤+投递，采完即投、投完再采。
      yield 之后的拟人动作（详情页浏览、批次停顿）在调用方投完该词后执行。

    v22.1 关键修正（0910 实测）：
      页面停留在 /job_detail/ 详情页时调用 joblist 搜索接口，BOSS 返回
      code:37「您的环境存在异常」。原因不是"调接口"本身，而是调用上下文
      与接口语义不符（搜索接口却从详情页发出）。
      修正：每个关键词先"真实导航"到该词的搜索页并等页面加载完，再从该
      页上下文调接口 —— 与 v21 一直好用的请求模式完全一致。

    v22.2.5 拟人化：
      - 每词翻页数随机 2~max_pages（真人不会每个词都翻到底）
      - 翻页/导航间隔用 human_delay 长尾分布，不再等距
      - 导航后在页面模拟滚动；词间约 40% 概率点开一个岗位详情页停留
      - 每 HUMAN_BATCH 个词插入一次 45~90 秒长停顿

    v22.2.6 按 main() 给定的优先级顺序采集（数据开发 > 数据仓库 > ETL > BI > 其余）。
    """
    seen = set()
    order = list(keywords)
    total_kw = len(order)
    print(f"  采集顺序: {' / '.join(order)}")
    for idx, kw in enumerate(order, 1):
        enc = urllib.parse.quote(kw)
        search_url = build_search_url(kw, city_code)
        cdp.eval(f"window.location.href='{search_url}'")
        time.sleep(random.uniform(4.5, 9.0))
        human_scroll(cdp)
        # 等搜索页真正渲染出卡片，确认页面就位再调接口
        for _w in range(5):
            n = cdp.eval("document.querySelectorAll('.job-card-box').length")
            if n and int(n) > 0:
                break
            time.sleep(1.5)

        # 真人不会每个词都翻到底：2~max_pages 随机
        page_limit = max_pages if max_pages <= 2 else random.randint(2, max_pages)
        got_kw, page, kw_jobs = 0, 1, []
        while page <= page_limit:
            jobs, err = fetch_joblist(cdp, enc, city_code, page)
            if err:
                if err.startswith('code_37') or 'security' in err.lower():
                    raise RiskControlError(f"风控触发：{err}")
                print(f"  page {page}: 接口异常 {err} -> 停该词")
                break
            if not jobs:
                break
            new = 0
            for j in jobs:
                k = f"{j['jobId']}_{j['company']}"
                if k in seen or not j['jobId']:
                    continue
                seen.add(k)
                j['_kw'] = kw
                kw_jobs.append(j)   # v22.2.7: 只累积本词，交给调用方即时投递
                new += 1
            got_kw += new
            print(f"  page {page}: {len(jobs)} jobs, +{new} new (该词累计 {got_kw})")
            if new == 0:
                break
            page += 1
            if page <= page_limit:
                time.sleep(human_delay())
        print(f"  关键词 [{kw}] 采集 {got_kw} 个（翻 {page - 1} 页）")

        # v22.2.7: 本词采完立刻交给调用方过滤+投递；下面的拟人动作
        # 会等调用方投完这个词之后才继续执行
        yield kw, kw_jobs

        # 拟人：看完一批岗位，随机点开一个详情页停留一下再退回列表
        if kw_jobs and idx < total_kw and random.random() < 0.4:
            pick = random.choice(kw_jobs[:8])
            stay = random.uniform(4.0, 9.0)
            cdp.eval(f"window.location.href='https://www.zhipin.com/job_detail/{pick['jobId']}.html'")
            print(f"    [拟人] 点开详情：{(pick['position'] or '')[:18]} @ "
                  f"{(pick['company'] or '')[:12]} 停留 {stay:.0f}s")
            time.sleep(stay)
            cdp.eval(f"window.location.href='{search_url}'")
            time.sleep(random.uniform(3.0, 6.0))
            human_scroll(cdp)

        # 拟人：每 HUMAN_BATCH 个词歇一口气
        if idx % HUMAN_BATCH == 0 and idx < total_kw:
            pause = random.uniform(45.0, 90.0)
            print(f"    [拟人] 批次间停顿 {pause:.0f}s ...")
            time.sleep(pause)


def collect_all(cdp, keywords, city_code, max_pages):
    """一次性收齐所有岗位 —— 保留旧接口，单元测试与外部调用仍可用。

    v22.2.7: 主流程已改用 iter_collect 边采边投，此函数仅作兼容包装。
    """
    all_jobs = []
    for _kw, _jobs in iter_collect(cdp, keywords, city_code, max_pages):
        all_jobs.extend(_jobs)
    return all_jobs


def iter_jobs(cdp, keywords, city_code, max_pages, risk_holder=None):
    """逐词采集 + 词内排序，逐个产出岗位 —— 主流程边采边投用。

    v22.2.7: 每采完一个关键词就立刻排序并产出它的岗位，主流程的投递循环
    边消费边投递，实现"采完即投、投完再采下一个词"。
    关键词优先级由 keywords 列表顺序保证；词内保持"非外包优先"。

    risk_holder: 可选 dict。采集中途若触发风控，把异常对象放进去而不直接
    抛出，让调用方的 for 循环自然结束、已投出的记录得以保留，循环后再统一处理。
    """
    try:
        for _kw, kw_jobs in iter_collect(cdp, keywords, city_code, max_pages):
            if not kw_jobs:
                continue
            kw_jobs.sort(key=lambda _j: 1 if is_outsource(
                decode_font(_j['company']), decode_font(_j['position']), _j['tags']) else 0)
            print(f"\n  --- 【{_kw}】候选 {len(kw_jobs)} 个（词内非外包优先）---")
            for _j in kw_jobs:
                yield _j
    except RiskControlError as exc:
        if risk_holder is not None:
            risk_holder['exc'] = exc
        else:
            raise

# ============ v22 投递层：详情页直投 ============

def apply_via_detail(cdp, job):
    """直接打开职位详情页投递。返回 (status, detail)"""
    jid = job['jobId']
    url = f"https://www.zhipin.com/job_detail/{jid}.html"
    cdp.eval(f"window.location.href='{url}'")
    time.sleep(random.uniform(2.5, 4.0))

    # 1. 页面是否可用
    body_len = cdp.eval("document.body ? document.body.innerText.length : 0")
    if not body_len or int(body_len) < 200:
        time.sleep(3)
        body_len = cdp.eval("document.body ? document.body.innerText.length : 0") or 0
        if int(body_len) < 200:
            return 'PAGE_EMPTY', ''

    # 2. 标题校验（防串号）
    pos_page = (cdp.eval("(document.querySelector('.job-name')||document.querySelector('h1')||{}).textContent||''") or '').strip()
    if pos_page and job['position']:
        p = job['position'][:6]
        if p not in pos_page:
            return 'MISMATCH', f'page={pos_page[:20]}'
    # 职位已关闭
    if any(k in pos_page for k in ['职位已关闭', '不存在', '已下线']):
        return 'CLOSED', ''

    # 3. 点"立即沟通"
    res = cdp.eval("""(function() {
        var a = document.querySelector('a.btn-startchat') || document.querySelector('.btn-startchat');
        if (!a) return 'nf';
        var t = (a.textContent || '').trim();
        if (a.className.indexOf('is-disabled') >= 0) return 'disabled';
        if (t.indexOf('继续') >= 0) return 'contacted';
        a.click();
        return 'ok';
    })()""")
    if res in ('nf', 'disabled'):
        return 'NO_BUTTON', str(res)
    if res == 'contacted':
        return 'ALREADY', ''

    # 4. 等弹窗 / 已发送
    time.sleep(random.uniform(1.8, 3.0))
    dlg = cdp.eval("""(function(){
        var d = document.querySelector('.greet-boss-dialog') || document.querySelector('.dialog-container') || document.querySelector('.dialog-wrap');
        return d ? d.textContent.substring(0, 200) : '';
    })()""") or ''
    if dlg and ('已向' in dlg or '发送' in dlg or 'BOSS' in dlg):
        cdp.eval("""(function(){
            var btns = document.querySelectorAll('.sure-btn, .btn-sure, .dialog-container .btn');
            for (var i=0;i<btns.length;i++){
                var t = (btns[i].textContent||'').trim();
                if (t === '继续沟通' || t === '确定' || t === '知道了') { btns[i].click(); return 'ok'; }
            }
            return 'no';
        })()""")
        time.sleep(1)
        return 'OK', dlg[:40].replace('\n', ' ')
    # 没弹窗：可能直接进了聊天或已沟通
    return 'OK_NODLG', dlg[:40].replace('\n', ' ')

def preflight(cdp, city_code='101010100'):
    """开跑前健康检查（v22.1 修正）。

    曾用前端 cookie 判断登录 —— 错误：BOSS 的登录凭证是 HttpOnly cookie，
    JS 读不到，该检查会误报"未登录"并把正常跑批全拦下来。

    改为**功能探测**：拿探针词page1，看三件事
      1. code 是否为 0（非 0 = 风控/异常）
      2. 是否返回岗位
      3. 岗位是否带 salaryDesc
    风控冷却期 BOSS 会降级返回（只给 15 条且 salaryDesc 全空），
    此时开跑必然大批 NO_SALARY，直接终止等待恢复。
    返回 (ok: bool, msg: str)
    """
    enc = urllib.parse.quote('数据开发')
    jobs, err = fetch_joblist(cdp, enc, city_code, 1)
    if err:
        return False, f"接口异常 {err}"
    if not jobs:
        return False, "接口返回 0 岗位（可能风控或页面异常）"
    with_sal = sum(1 for j in jobs if j.get('salary'))
    if with_sal == 0:
        return False, (f"返回 {len(jobs)} 条但薪资全空 —— BOSS 风控降级中，"
                       f"此时开跑会全被 NO_SALARY 拦掉，建议稍后重试")
    return True, f"正常（{len(jobs)} 条，带薪资 {with_sal} 条）"

def main():
    import sys as _sys
    DRY = '--dry' in _sys.argv
    print("=" * 60)
    _tgt = CFG['profile'].get('target_role') or '未设置'
    _city = CFG['search'].get('city_name') or CFG['search'].get('city_code')
    _out = '投外包' if APPLY_OUTSOURCING else '不投外包'
    print(f"BOSS直聘 自动投递 v1.0.0  |  目标：{_tgt} ｜ 城市：{_city} ｜ {_out}"
          + ("  [DRY-RUN 只筛选不投递]" if DRY else ""))
    print("=" * 60)
    t0 = datetime.now()

    conn = init_db()
    ws_url = get_ws_url()
    cdp = CDP(ws_url)
    print(f"Connected: {cdp.eval('document.title')}")

    # v22.2.4: 关键词 14→12（去掉与 '大数据'/'数仓' 语义重叠的 'Spark'、'离线数仓'），
    #          页数 5→3，翻页与导航间隔加长 —— 降低单轮请求量，规避采集中途触发 code:37。
    # 按关键词在 config.search.keywords 中的顺序优先投递。
    #          该顺序同时决定「采集顺序」与「投递优先级」：
    #          - 中途若被风控打断，对口岗位已经先采到手里
    #          - 单轮 40 个额度也会优先分配给这 4 个词的岗位
    keywords = list(CFG['search'].get('keywords') or _DEFAULT_CFG['search']['keywords'])
    city_code = str(CFG['search'].get('city_code') or '101010100')
    max_pages = 3
    # 单轮投递上限由 config.run.max_apply_per_run 控制。
    # 每天跑 2 轮（配合下方 DAILY_LIMIT=100）正好投满 100 个，且单轮密度减半 ——
    # 投递层是本项目风控暴露最大的环节，单轮越短越接近"真人投一批"的形态。
    max_apply = 50

    # v22.2.8 当日总量保护：单轮上限之外再收敛一次 —— 同日多轮叠加时，
    # 按"每日上限 - 今日已投"限制本轮数量，避免超过平台阈值（约 100~150 次）触发风控。
    DAILY_LIMIT = 100
    _c = conn.cursor()
    _c.execute("SELECT COUNT(*) FROM applications WHERE apply_date=date('now','localtime')")
    _today_done = _c.fetchone()[0]
    _remain_today = DAILY_LIMIT - _today_done
    if _remain_today <= 0:
        print(f"\n!! 今日已投 {_today_done} 个，已达每日上限 {DAILY_LIMIT} —— 本轮不投递。")
        conn.close()
        return
    if _remain_today < max_apply:
        print(f"\n今日已投 {_today_done} 个，本轮上限收敛为 {_remain_today} 个"
              f"（每日上限 {DAILY_LIMIT}）")
        max_apply = _remain_today

    # 薪资门槛由 config.salary 控制。
    #   对口岗（ETL/数据开发/数据仓库）在哈市/北方普遍挂 10-15K / 12-15K，
    #   16K 门槛仍会把这批系统砍掉。放到 15K 后 10-15K / 12-15K 重新可投。
    #   min_salary_k = 14 → 判定 si[1] <= 14 才拒，即上沿须 ≥15K。
    # 薪资门槛全部来自 config.json 的 salary 段：
    #   min_top_k  区间上沿须高于该值（15-20K 通过 / 12-15K 被拒）
    #   floor_k    起薪下限，低于此值拒；0 表示不启用
    #   max_bottom_k 区间下沿高于此值拒（挡掉资深岗）
    salary_floor_k = float(CFG['salary'].get('floor_k', 0) or 0)
    min_salary_k = float(CFG['salary'].get('min_top_k', 16))
    max_salary_k = float(CFG['salary'].get('max_bottom_k', 35))
    score_threshold = int(CFG['run'].get('score_threshold', 50))

    # 搜索接口必须从 zhipin.com 页面上下文发出，先导航再做健康检查。
    ensure_zhipin_page(cdp, city_code=city_code)

    # ---- 开跑前健康检查：接口是否正常返回带薪资的岗位 ----
    ok, msg = preflight(cdp, city_code=city_code)
    if not ok:
        print("\n" + "!" * 60)
        print("!! 接口健康检查未通过 —— 已终止，避免白跑一轮")
        print(f"!! {msg}")
        print("!! 处理：等待几分钟让风控冷却，或确认 Chrome 页面正常后重跑。")
        print("!" * 60)
        return
    print(f"接口健康检查: {msg}")

    # ---------- 边采边投（v22.2.7，0911 用户指令）----------
    # 原设计是"12 个词全采完 -> 统一排序 -> 统一投递"，有两个硬伤：
    #   ① 前 12 分钟一个都投不出去，进度完全不可见
    #   ② 中途被风控打断就整轮白跑（0911 实测发生过一次）
    # 现改为：采完一个关键词就立刻投它的岗位，投完再采下一个词。
    # 关键词优先级由 keywords 列表顺序保证（数据开发 > 数据仓库 > ETL > BI > 其余）。
    print("\n[采集+投递] 边采边投：采完一个关键词即投递该词的岗位 ...")
    _risk = {}
    jobs = iter_jobs(cdp, keywords, city_code, max_pages, risk_holder=_risk)

    applied = 0
    stats = {}
    # 熔断：连续 N 次非成功投递说明大概率触发风控/页面异常，立即停手，
    # 不要继续硬刷（0910 用户明确要求防封号）。
    consec_fail = 0
    MAX_CONSEC_FAIL = 5
    for job in jobs:
        if applied >= max_apply:
            print("  (达到单轮上限)")
            break
        if consec_fail >= MAX_CONSEC_FAIL:
            print(f"\n  !! 连续 {consec_fail} 次投递失败 -> 熔断停止（疑似风控或页面异常）")
            break

        co = decode_font(job['company'])
        pos = decode_font(job['position'])
        sal = job['salary']

        def rej(r):
            stats[r] = stats.get(r, 0) + 1
            print(f"  - [{job['_kw']}] {pos[:32]} | {co[:20]} | {sal} -> {r}")

        if not pos or not co:
            rej('EMPTY'); continue
        if co == 'BOSS直聘':
            rej('PLACEHOLDER'); continue
        if job['goldHunter']:
            rej('HEADHUNTER'); continue
        if is_blacklisted(co):
            rej('BLACK'); continue
        if is_headhunter(co, pos):
            rej('HEADHUNTER_TEXT'); continue
        if is_internship(pos, sal, job['tags']):
            rej('INTERN'); continue
        if is_onsite_interview(pos, job['tags']):
            rej('ONSITE'); continue
        # 外包不再拦截，只做排序优先级（见阶段1.5）。
        # BOSS_OUTSOURCE=0 时恢复"外包直接跳过"的旧行为。
        if not APPLY_OUTSOURCING and is_outsource(co, pos, job['tags']):
            rej('OUTSOURCE'); continue

        si = parse_salary(sal)
        # v22.2.13: 上沿必须 > min_salary_k（现值 17 → 要求上沿 ≥18K）。
        if si and si[1] <= min_salary_k:
            rej(f'LOW(max={si[1]}K)'); continue
        # v22.2.12: 下限门槛默认关闭（salary_floor_k = 0 时不启用）；
        #   将来需要"起薪不得低于 N K"时把 salary_floor_k 改回 N 即生效。
        if salary_floor_k and si and si[0] < salary_floor_k:
            rej(f'LOWFLOOR(min={si[0]}K)'); continue
        if si and si[0] > max_salary_k:
            rej(f'HIGH(min={si[0]}K)'); continue
        if si is None:
            rej('NO_SALARY'); continue

        if already_applied(conn, job['jobId'], co):
            stats['APPLIED_30D'] = stats.get('APPLIED_30D', 0) + 1
            continue
        # v22.2.2: 恢复 0807 放宽 —— BOSS 不在线不再拦截（招呼消息会留存，HR 上线可见），
        # 仅标注 [离线]。v22.2 原行为为下方 rej('OFFLINE') 直接跳过。
        _offline = not job['bossOnline']

        sc = score_job(pos, sal, co)
        if sc < score_threshold:
            rej(f'LOWSCORE({sc})'); continue

        # 终审保险
        if any(k in (pos + sal) for k in ['实习','校招','在校','在读','应届','无经验','兼职','日结','秋招','春招','提前批','管培','届']):
            rej('FIN_INTERN'); continue
        if 'java' in pos.lower() and not any(w in pos.lower() for w in ['数据','数仓','数据库','etl','bi','spark','hive','flink','python','sql','采集','清洗','报表']):
            rej('PURE_JAVA'); continue
        if '治理' in pos:
            rej('GOVERNANCE'); continue
        _fun = ['产品经理','产品专家','产品运营','产品负责人','产品工程师','市场bd','bd经理','市场经理','市场专员','销售','售前','解决方案','实施','交付','商务','营销','推广','运营专员','内容运营','用户运营','数据运营','大客户','渠道','招商','项目经理','讲师','培训','顾问','班主任','督导','客服']
        if any(w in pos for w in _fun):
            rej('FUNC'); continue
        if any(k in pos for k in ['高提成','销冠','月均','回款','单子','房抵','房源','抵押','轻松','坐班','底薪','独家','催收','提成','网销','保底','无责','精准数据','精准客源','日结','高薪','月入过万','稳定月薪','轻松月入','大客户代表','客户经理','销售顾问','电话销售','贷款','信贷专员','信贷销售','信贷经理','信贷业务','信贷员','信贷电销','信贷推广','信贷客服','分期','秒批','放款','额度','征信','中介','年薪','首推','开单','必开单','无负激励','接受小白','主管带','到点下班','一手数据','王牌','签约','助贷','重组','月入','日入','爆单','业绩','邀约','话术','好单','意向客户','成交','佣金','返点','垫资','养卡']):
            rej('SALES_TALK'); continue

        # 投递
        print(f"  > [{job['_kw']}]{'[离线]' if _offline else ''} {pos[:34]} | {co[:20]} | {sal} | 分{sc}", end=' ', flush=True)
        if DRY:
            applied += 1
            stats['DRY_PASS'] = stats.get('DRY_PASS', 0) + 1
            print(f"-> 可投 ({applied})")
            continue
        status, info = apply_via_detail(cdp, job)
        if status in ('OK', 'OK_NODLG'):
            record(conn, job['jobId'], co, pos, sal, sc, '默认招呼语')
            applied += 1
            consec_fail = 0
            print(f"-> {status} ✔ ({applied}/{max_apply}) {info}")
            # 防封号：投递间隔拉长到 3~5.5s，接近真人逐个查看职位后沟通的节奏
            time.sleep(human_delay(fast=(3.0, 5.5), slow=(8.0, 14.0),
                                   away=(20.0, 35.0), p_fast=0.85, p_slow=0.97))
        elif status == 'ALREADY':
            record(conn, job['jobId'], co, pos, sal, sc, '已沟通过')
            stats['ALREADY'] = stats.get('ALREADY', 0) + 1
            consec_fail = 0
            print("-> ALREADY(已沟通过)")
            time.sleep(random.uniform(1.0, 2.0))
        else:
            stats[status] = stats.get(status, 0) + 1
            consec_fail += 1
            print(f"-> {status} {info} (连续失败 {consec_fail}/{MAX_CONSEC_FAIL})")
            time.sleep(random.uniform(1.0, 2.0))

    if _risk.get('exc'):
        print("\n" + "!" * 60)
        print(f"!! {_risk['exc']}")
        print("!! 已立即终止整轮；本轮不重试、不换词、不继续投递。")
        print(f"!! 本轮已投出 {applied} 个，记录已落库不会丢失。")
        print("!" * 60)

    dt = (datetime.now() - t0).total_seconds()
    print("\n" + "=" * 60)
    print(f"完成！本次投递 {applied} 个，耗时 {int(dt)}s")
    print("\n拒绝/跳过统计：")
    for k, v in sorted(stats.items(), key=lambda x: -x[1]):
        print(f"  {k:16s} {v}")
    print("=" * 60)
    conn.close()

if __name__ == '__main__':
    main()
