# -*- coding: utf-8 -*-
"""语音/对话交互入口（v2.0 新增）：边聊边防忽悠。

零依赖分层设计（逐级降级，任何环境都可用）：
- TTS：pyttsx3（可选）→ Windows SAPI（PowerShell 5.1 System.Speech，系统自带）→ 终端打印
- STT：speech_recognition（可选）→ Windows SAPI 听写 → input() 文本输入
- 所有意图均可「说」或「打字」完成；speak/listen/executor 全部可注入，方便测试。

支持意图（口语化，优先级从高到低）：
- quit    「退出 / 再见」
- help    「帮助 / 你会什么」
- kbstats 「查验统计 / 我查过什么 / 查验记录」→ 查验历史数据库总览播报（v2.1）
- history 「复查 / 上次查 + 6 位代码」→ 读回上次查验结论并对比（v2.1）
- wmp     说出 14 位登记编码（Z 开头）→ 银行理财编码核验
- route   「看看这个产品 / 这是什么产品 + 名字」→ 全品类路由
- manager 「查一下经理 / 经理背调 + 6 位代码」→ 基金经理背调
- checkup 「体检 + 6 位代码」→ 基金红旗体检
- profile 「风险测评 / 问卷」→ 风险画像
- talk    「经理说… / 帮我分析这句话 / 防忽悠」→ 话术红旗分析（默认兜底意图）
体检/背调/话术结果自动写入查验历史库（demo 模式不落库），可说「复查 005827」回看。

用法：
  python voice_interface.py                 # 语音/文字会话
  python voice_interface.py --text "经理说保本保息稳赚不赔"   # 单条直达
  python voice_interface.py --text "..." --no-tts            # 只要文字输出
  python voice_interface.py --demo                            # 演示模式（不联网）
"""
import argparse
import re
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True  # 交付包禁止 .pyc 字节码残留

SKILL_DIR = Path(__file__).resolve().parent.parent
if str(SKILL_DIR / "scripts") not in sys.path:
    sys.path.insert(0, str(SKILL_DIR / "scripts"))

import pytext  # noqa: E402  （控制台编码只在 main() 里改道，导入期不动 stdout）

# PowerShell 5.1（Windows 自带，System.Speech 免安装）
_PS_EXE = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"

# ============================================================
# 1. 文本归一化 + 口语指令解析
# ============================================================

_FULLWIDTH_OFFSET = 0xFEE0  # 全角 → 半角偏移（！～ 区间）

# 常见中英文标点（去标点用；re.escape 构造字符类，避免手写转义陷阱）
_PUNCT_CHARS = (
    "，。！？、；：“”‘’（）《》【】"
    ",.!?;:\"'()[]{}<>~`@#$%^&*_+=/\\|-"
)
_PUNCT_RE = re.compile("[" + re.escape(_PUNCT_CHARS) + "]")

_CN_DIGIT_MAP = {
    "零": "0", "〇": "0", "○": "0", "洞": "0",
    "一": "1", "幺": "1", "二": "2", "两": "2", "三": "3",
    "四": "4", "五": "5", "六": "6", "七": "7", "八": "8", "九": "9",
}


def normalize_text(text):
    """归一化用户输入：去首尾空白、全角转半角、小写、去常见标点。"""
    if not text:
        return ""
    out = []
    for ch in text.strip():
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E:
            ch = chr(code - _FULLWIDTH_OFFSET)
        out.append(ch)
    s = "".join(out).lower()
    s = _PUNCT_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def cn_digits_to_arabic(text):
    """把中文数字读法逐字转成阿拉伯数字（如「零零五八二七」→ 005827）。"""
    if not text:
        return ""
    return "".join(_CN_DIGIT_MAP.get(ch, ch) for ch in text)


def extract_fund_code(text):
    """提取 6 位基金代码。

    不用 \\b 词边界——Unicode 下汉字也是单词字符，「基金005827」会失效；
    改用数字守卫。支持中文数字读法。
    """
    if not text:
        return None
    m = re.search(r"(?<!\d)(\d{6})(?!\d)", cn_digits_to_arabic(text))
    return m.group(1) if m else None


def extract_wmp_code(text):
    """提取银行理财登记编码（Z+13 位数字，共 14 位），大小写不敏感。"""
    if not text:
        return None
    m = re.search(r"([zZ]\d{13})(?!\d)", text)
    return m.group(1).upper() if m else None


def parse_choice(text, n=4, options=None):
    """把口语回答归到 1..n 的选项号；听不懂返回 None（由调用方决定重问还是放弃）。

    先按选项原文匹配再取数字：用户答「亏 3% 就受不了」其实是第 1 项，
    先抠数字会读成 3。两条路都走不通才要重问，不许瞎猜一档。
    """
    if text is None:
        return None
    s = cn_digits_to_arabic(normalize_text(text))
    if not s:
        return None
    if options:
        hits = [i for i, opt in enumerate(options, 1)
                if normalize_text(opt) and normalize_text(opt) in s]
        if len(hits) == 1:
            return hits[0]
    for m in re.finditer(r"\d+", s):
        v = int(m.group(0))
        if 1 <= v <= n:
            return v
    return None


class Command:
    """解析后的语音指令。"""

    def __init__(self, action, code=None, query=None, talk_text=None, raw=""):
        self.action = action          # quit/help/wmp/route/manager/checkup/profile/talk/unknown
        self.code = code              # 6 位基金代码 / 14 位登记编码
        self.query = query            # 产品名关键词
        self.talk_text = talk_text    # 待分析的销售话术原文（不丢标点）
        self.raw = raw


QUIT_WORDS = ("退出", "再见", "拜拜", "结束会话", "不聊了", "关闭程序")
HELP_WORDS = ("帮助", "怎么用", "你会什么", "有什么功能", "能干什么", "命令列表")
PROFILE_WORDS = ("风险测评", "风险问卷", "问卷", "测一测我", "评估我", "风险偏好", "风险画像")
ROUTE_WORDS = ("什么产品", "什么品类", "什么类型", "看看这个产品", "路由", "查产品",
               "这个产品", "这产品", "能买吗", "靠谱吗", "是正规的吗")
TALK_WORDS = ("话术", "防忽悠", "忽悠", "分析这句话", "分析这段", "帮我分析",
              "经理说", "销售说", "他说", "她说", "对方说", "聊天记录", "录音")
MANAGER_WORDS = ("经理背调", "背调", "查经理", "查查经理", "基金经理", "谁在管")
CHECKUP_WORDS = ("体检", "红旗", "查一下这只", "查这只", "这只基金", "这只怎么样")
HISTORY_WORDS = ("复查", "上次体检", "上次查", "查过的", "重新体检", "再看一下", "历史体检")
KB_WORDS = ("查验统计", "查过什么", "查过哪些", "查验记录", "知识库统计", "都查过")

# 话术分析触发词（用于从「原文」里切出被引述的销售话术）
_QUOTE_TRIGGERS = ("经理说", "销售说", "对方说", "他说", "她说", "跟我说", "告诉我说")
_PREFIX_TRIGGERS = ("帮我分析这句话", "帮我分析这段话", "帮我分析", "分析这句话",
                    "分析这段", "防忽悠", "分析一下", "分析话术", "话术分析")


def _strip_product_verbs(raw):
    """去掉路由指令里的动词/停用词，剩下产品名关键词。"""
    t = raw
    for w in ROUTE_WORDS + ("看看", "查一下", "一下", "帮我", "请问", "的"):
        t = t.replace(w, " ")
    t = re.sub(r"\s+", " ", t).strip()
    return t or None


def parse_command(text):
    """把口语/文本输入解析为 Command（纯函数，可测试）。

    优先级：退出 > 帮助 > 测评 > 查验统计 > 复查 > 理财编码 > 基金代码（背调/体检）>
    话术分析（含「经理说…」引述）> 产品路由 > 未知。
    注：话术引述优先于路由——「经理说：这个产品保本保息」是待分析的话，不是产品名。
    """
    raw = normalize_text(text)
    text = text or ""
    cmd = Command("unknown", raw=raw)
    if not raw:
        return cmd
    if any(w in raw for w in QUIT_WORDS):
        cmd.action = "quit"
        return cmd
    if any(w in raw for w in HELP_WORDS):
        cmd.action = "help"
        return cmd
    if any(w in raw for w in PROFILE_WORDS):
        cmd.action = "profile"
        return cmd
    if any(w in raw for w in KB_WORDS):
        cmd.action = "kbstats"
        return cmd
    if any(w in raw for w in HISTORY_WORDS):
        cmd.action = "history"
        cmd.code = extract_fund_code(raw)
        return cmd
    wcode = extract_wmp_code(raw)
    if wcode:
        cmd.action = "wmp"
        cmd.code = wcode
        return cmd
    fcode = extract_fund_code(raw)
    if fcode:
        if any(w in raw for w in MANAGER_WORDS):
            cmd.action = "manager"
            cmd.code = fcode
            return cmd
        cmd.action = "checkup"
        cmd.code = fcode
        return cmd
    if any(w in raw for w in TALK_WORDS):
        cmd.action = "talk"
        cmd.talk_text = _extract_talk_text(text)
        return cmd
    if any(w in raw for w in ROUTE_WORDS):
        cmd.action = "route"
        cmd.query = _strip_product_verbs(raw)
        return cmd
    # 兜底：没有触发词但出现了引述句式（如直接粘贴「他说年化十个点」）
    quoted = _extract_talk_text(text)
    if quoted:
        cmd.action = "talk"
        cmd.talk_text = quoted
        return cmd
    # 说了体检类动词但没给代码：与其回「没听懂」，不如把六位代码要回来
    if any(w in raw for w in CHECKUP_WORDS):
        cmd.action = "checkup"
        cmd.code = None
    return cmd


def _extract_talk_text(original):
    """从原始输入切出被引述的销售话术（保留标点供规则引擎匹配）。

    两种句式：「经理说：保本保息」→ 取冒号后；「帮我分析这句话：…」→ 取触发词后。
    都取不到时返回空串，由执行器引导用户补充。
    """
    if not original:
        return ""
    for trig in _QUOTE_TRIGGERS:
        idx = original.find(trig)
        if idx >= 0:
            seg = original[idx + len(trig):].lstrip("：:，, \t")
            if seg.strip():
                return seg.strip()
    for trig in _PREFIX_TRIGGERS:
        idx = original.find(trig)
        if idx >= 0:
            seg = original[idx + len(trig):].lstrip("：:，, \t")
            if seg.strip():
                return seg.strip()
    return ""


# ============================================================
# 2. 语音引擎（TTS / STT，分层降级）
# ============================================================


def _ps_escape(text):
    """转义 PowerShell 单引号字符串。"""
    return text.replace("`", "``").replace("'", "''")


def sapi_speak(text):
    """Windows SAPI 朗读（System.Speech，零依赖；非 Windows/失败抛异常）。"""
    if sys.platform != "win32":
        raise RuntimeError("SAPI 仅支持 Windows")
    script = (
        "Add-Type -AssemblyName System.Speech;"
        "(New-Object System.Speech.Synthesis.SpeechSynthesizer).Speak('%s')" % _ps_escape(text)
    )
    subprocess.run([_PS_EXE, "-NoProfile", "-Command", script],
                   check=True, timeout=60, capture_output=True)


def sapi_listen(timeout=8.0):
    """Windows SAPI 听写识别一次（返回识别文本，无结果返回空串）。"""
    if sys.platform != "win32":
        raise RuntimeError("SAPI 仅支持 Windows")
    script = (
        "Add-Type -AssemblyName System.Speech;"
        "$e = New-Object System.Speech.Recognition.SpeechRecognitionEngine;"
        "$e.SetInputToDefaultAudioDevice();"
        "$e.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar));"
        "$r = $e.Recognize([TimeSpan]::FromSeconds(%s));" % timeout +
        "if ($r) { $r.Text }"
    )
    proc = subprocess.run([_PS_EXE, "-NoProfile", "-Command", script],
                          capture_output=True, text=True, timeout=timeout + 30)
    return (proc.stdout or "").strip()


class Speaker:
    """TTS：pyttsx3 → SAPI → 终端打印，逐级降级。"""

    def __init__(self, engine="auto"):
        self.engine = engine
        self.last_used = None

    def _try_pyttsx3(self, text):
        try:
            import pyttsx3  # 可选依赖
            eng = pyttsx3.init()
            eng.say(text)
            eng.runAndWait()
            return True
        except Exception:
            return False

    def say(self, text):
        if not text:
            return
        print("\U0001F50A %s" % text)  # 终端始终可见（无音频环境也能用）
        if self.engine == "off":
            self.last_used = "off"
            return
        if self.engine in ("auto", "pyttsx3") and self._try_pyttsx3(text):
            self.last_used = "pyttsx3"
            return
        if self.engine in ("auto", "sapi"):
            try:
                sapi_speak(text)
                self.last_used = "sapi"
                return
            except Exception:
                pass
        self.last_used = "print"


class Listener:
    """STT：speech_recognition → SAPI 听写 → input() 文本，逐级降级。"""

    def __init__(self, engine="auto", stt_timeout=8.0):
        self.engine = engine
        self.stt_timeout = stt_timeout
        self.last_used = None

    def _try_sr(self):
        try:
            import speech_recognition as sr  # 可选依赖
            rec = sr.Recognizer()
            with sr.Microphone() as source:
                print("  （正在聆听…）")
                audio = rec.listen(source, timeout=self.stt_timeout)
            return rec.recognize_google(audio, language="zh-CN")
        except Exception:
            return None

    def listen(self, prompt="请说指令（或直接打字）"):
        if self.engine in ("auto", "sr"):
            got = self._try_sr()
            if got:
                self.last_used = "sr"
                return got
        if self.engine in ("auto", "sapi") and sys.platform == "win32":
            try:
                print("  （正在聆听…说「退出」结束）")
                got = sapi_listen(self.stt_timeout)
                if got:
                    self.last_used = "sapi"
                    return got
            except Exception:
                pass
        self.last_used = "text"
        try:
            return input("%s> " % prompt).strip()
        except (EOFError, KeyboardInterrupt):
            return "退出"


# ============================================================
# 3. 动作执行器（意图 → 真实分析，返回口语化播报文本）
# ============================================================

HELP_TEXT = (
    "我是你的理财防坑顾问，可以这样说：一，把客户经理的原话告诉我，"
    "比如「经理说这个保本保息」，我帮你扫话术红旗；二，说产品名字加「这个产品能买吗」，"
    "我告诉你它属于什么品类、去哪官方核验；三，说「体检」加六位基金代码，"
    "我做基金红旗体检；四，说「查经理」加六位代码，我背调基金经理；"
    "五，直接念十四位理财登记编码，我帮你核格式；六，说「风险测评」做问卷；"
    "七，说「复查」加六位代码，回看上次体检结果；八，说「查验统计」，"
    "我汇报你都查过什么、红旗多不多。说「退出」结束会话。"
)


class DefaultExecutor:
    """把语音意图接到本 skill 的真实脚本（懒加载；联网动作失败时诚实降级）。

    v2.1：话术/体检/背调结果自动写入查验历史库（demo 模式不落库），
    支持口令「复查 + 代码」回看上次结论、「查验统计」播报总览。
    """

    def __init__(self, demo=False, db_path=None):
        self.demo = demo
        self.db_path = db_path
        self.risk_level = None   # 会话内测出的 R1-R5，供后续「体检 代码」按档核对

    def _store(self, fn, *a, **kw):
        """落库统一入口：任何失败静默跳过（不影响对话主流程）。"""
        if self.demo:
            return None
        try:
            return fn(*a, db_path=self.db_path, **kw)
        except Exception:  # noqa: BLE001
            return None

    # ---------- 话术分析（离线） ----------
    def talk(self, talk_text):
        import talk_analyzer as ta
        if not (talk_text or "").strip():
            return ("请把客户经理的原话发给我，比如「经理说这个保本保息稳赚不赔」，"
                    "我逐条对照红旗话术帮你分析。")
        res = ta.analyze(talk_text)
        self._store(ta.store_result, res)
        parts = [res["verdict"]]
        if res["findings"]:
            first = res["findings"][0]
            parts.append("命中 %d 条，最重的一条是「%s」：%s 下一步：%s"
                         % (len(res["findings"]), first["话术"],
                            first["实际含义"], first["下一步"]))
        else:
            parts.append("没命中已知红旗话术，但话术干净不等于产品没问题，接着报产品名我给你路由核验。")
        if res["品类线索"]:
            parts.append("对话涉及：%s。" % "、".join(res["品类线索"]))
        return "".join(parts)

    # ---------- 产品路由（离线） ----------
    def route(self, query):
        import product_router as pr
        if not (query or "").strip():
            # 「这产品能买吗」整句都是停用词时，剥完是空的：要名字，别答「没能识别任何品类」
            return ("把产品名字或关键词告诉我，比如「平安鑫享分红险」「XX核心一号私募」，"
                    "我先判断它属于哪一品类、该去哪个官方系统核验。")
        res = pr.route(query)
        self._store(pr.store_result, res)
        if res["name"] == "未能识别":
            return ("「%s」没有命中任何已知品类。查不到对号入座本身就是红旗："
                    "要求销售给出发行机构全称和登记编码，逐一去官方系统核验，查不到就不买。" % query)
        lines = ["「%s」属于 %s。%s" % (query, res["name"], res["threshold"]),
                 "官方核验入口：%s。" % res["entry"]]
        if res.get("路由说明"):
            lines.append(res["路由说明"])
        lines.append("买前先核对：%s。" % res["check"][0])
        return "".join(lines)

    # ---------- 理财编码核验（离线） ----------
    def wmp(self, code):
        import check_wmp_code as cw
        ok, msg = cw.validate(code)
        # 与命令行/MCP 一致：编码核验也要进查验档案（v2.5 修）
        self._store(cw.store_result, code, ok, msg)
        if not ok:
            return "编码核验失败：%s" % msg
        return ("格式正确：%s。请本人登录中国理财网 chinawealth.com.cn，"
                "输入编码核验发行机构、产品名称、风险等级三要素是否与销售说的一致，"
                "有一项对不上就不买。" % code)

    # ---------- 基金体检（联网） ----------
    def checkup(self, code, risk=None):
        if self.demo:
            return "演示模式不联网。真实模式请说「体检 005827」，我会拉取天天基金数据做红旗体检。"
        if not code:
            # 只说了「体检」没给代码：把六位代码要回来，绝不能拿空代码去联网瞎查
            return ("要体检哪一只？把 6 位基金代码报给我，比如「体检 005827」。"
                    "代码在产品详情页或合同封面的「基金代码」一栏；只记得名字就说「查产品 名字」，"
                    "我先告诉你它是什么品类、去哪核验。")
        try:
            import redflag_scan as rs
            res = rs.scan(code, risk)
        except Exception as e:
            return "体检失败（%s）。请确认是 6 位公募基金代码，或稍后再试。" % e
        store_fn = getattr(rs, "store_result", None)
        r = self._store(store_fn, res) if store_fn else None
        findings = res["findings"]
        reds = [t for lvl, t, _ in findings if lvl == rs.RED]
        warns = [t for lvl, t, _ in findings if lvl == rs.WARN]
        parts = ["基金 %s 体检完成，共 %d 条提示。" % (code, len(findings))]
        if reds:
            parts.append("红灯 %d 条：%s。建议先别买。" % (len(reds), "；".join(reds)))
        elif warns:
            parts.append("没有红灯，但有 %d 条黄旗：%s，把反制问题问完再决定。"
                         % (len(warns), "；".join(warns)))
        else:
            parts.append("没有检出红旗，可以继续核对费率与回撤后决定。")
        cmp_ = (r or {}).get("compare") if isinstance(r, dict) else None
        if cmp_ and cmp_.get("prev_date"):
            parts.append("和你上次体检（%s）比：新增红旗 %d 条，消失 %d 条。"
                         % (cmp_["prev_date"], len(cmp_.get("new", [])),
                            len(cmp_.get("gone", []))))
        return "".join(parts)

    # ---------- 经理背调（联网） ----------
    def manager(self, code):
        if self.demo:
            return "演示模式不联网。真实模式请说「查经理 005827」，我背调现任基金经理。"
        try:
            import em_api as em
            import query_manager as qm
            pz = em.load_pingzhongdata(code)
            if not pz["managers"]:
                return "没有查到 %s 的现任经理信息。" % code
            mid = pz["managers"][0]["id"]
            mgr = em.manager_profile(mid)
        except Exception as e:
            return "背调失败（%s）。请确认是 6 位公募基金代码。" % e
        if not mgr["任职时间"]:
            return "经理 %s 档案解析失败，稍后再试。" % mid
        five = pz["managers"][0].get("power") or pz.get("five_scores") or {}
        name = qm.extract_name(mgr["简历"], mid)
        active = [f for f in mgr["基金列表"] if f["任期区间"].endswith("至今")]
        total_scale = sum(f["规模亿"] or 0 for f in active)
        self._store(self._store_manager, code, name, mgr, active, total_scale, five)
        parts = ["%s 的现任经理是 %s，累计任职 %s，在管 %d 只基金合计约 %.1f 亿。"
                 % (code, name, mgr["任职时间"], len(active), total_scale)]
        if mgr["任职年限"] is not None and mgr["任职年限"] < 3:
            parts.append("注意：从业不满 3 年，没经历过完整牛熊，业绩参考价值有限。")
        if len(active) > 8:
            parts.append("注意：一拖多在管 %d 只，精力分散，可能存在挂名产品。" % len(active))
        style = qm.style_summary({"基金列表": mgr["基金列表"]}, five)
        if style:
            parts.append("风格：%s。" % style)
        return "".join(parts)

    # ---------- 风险画像（会话内问卷 / 无输入通道时给引导） ----------
    def profile(self, ask=None):
        """ask(question)->answer：给了它就在会话里把 6 题跑完并落库。

        旧行为（只回一段引导话术）在没给代码的追问里等于什么都没做——
        用户说"风险测评"就该开始答题，不是被推荐去命令行。
        ask=None 时保留引导，供 MCP/测试等没有输入通道的调用方使用。
        """
        import risk_profile as rp
        if ask is None:
            return ("风险测评是 6 道单选题，命令行跑 python scripts/risk_profile.py 可交互作答，"
                    "测出 R1 到 R5 等级。记住：产品风险等级高于你的测评等级就是违规销售，可以直接拒绝；"
                    "销售让你照他说的选，本身就是黄旗。")
        answers = []
        total_q = len(rp.QUESTIONS)
        for i, (q, opts) in enumerate(rp.QUESTIONS, 1):
            tip = "；".join("%d.%s" % (j, o) for j, o in enumerate(opts, 1))
            prompt = "第 %d/%d 题：%s（%s）请回 1-%d" % (i, total_q, q, tip, len(opts))
            ans = None
            for attempt in range(3):
                raw = ask(prompt if attempt == 0
                          else "只回 1-%d 里的一个数字就行。%s" % (len(opts), prompt))
                ans = parse_choice(raw, len(opts), opts)
                if ans is not None:
                    break
            if ans is None:
                return ("第 %d 题连续三次没听懂（要 1-%d 的数字），问卷先停在这里。"
                        "你可以逐题重说「风险测评」，或跑 python scripts/risk_profile.py --answers 2,2,1,2,2,1。"
                        % (i, len(opts)))
            answers.append(ans)
        p = rp.profile_of(answers)
        self.risk_level = p["等级"].split()[0]   # 让「体检 代码」真的按这档核对
        self._store(rp.store_result, p, answers)
        # 各段模板自带句号，拼接前先剥掉，否则播报里出现「。。」
        alloc = p["配置建议"].rstrip("。")
        note = p["提醒"].rstrip("。")
        parts = ["你的风险画像是 %s，总分 %d/24。配置框架：%s。注意：%s"
                 % (p["等级"], p["总分"], alloc, note)]
        for c in p["特别警示"]:
            parts.append(c)
        parts.append("往后说「体检 代码」我会按 %s 这档核对产品风险等级是否超出你的测评。"
                     % p["等级"].split()[0])
        return "".join(parts)

    # ---------- 复查（v2.1，读查验历史库） ----------
    def history(self, code):
        if self.demo:
            return "演示模式没有历史记录。真实模式先「体检 005827」，再问「复查 005827」。"
        try:
            import check_store
            if not code:
                # 没给代码时说"查过的"→ 报清单，不能拿全局最近一条冒充用户问的那只
                rows = check_store.recent_objects(limit=8, db_path=self.db_path)
                if not rows:
                    return ("查验记录还是空的。说「体检 六位代码」或直接把客户经理的原话发给我，"
                            "查完都会自动存档，以后就能复查对比了。")
                lines = ["你查到过这些（按最近一次排）："]
                for r in rows:
                    lines.append("%s %s，末次 %s，红旗 %d 条（共查 %s 次）；"
                                 % (r.get("code"), r.get("name") or "", r.get("last_date"),
                                    r.get("reds") or 0, r.get("checks") or 0))
                lines.append("想细看哪一只？说「复查 代码」。")
                return "".join(lines)
            latest = check_store.latest_check(code=code, kind="fund",
                                              db_path=self.db_path)
        except Exception as e:  # noqa: BLE001
            return "读查验历史失败（%s）。" % e
        if not latest:
            return ("查验记录里还没有 %s 的体检。说「体检 %s」我现在就查，"
                    "查完会自动存档，以后可以直接复查对比。" % (code, code))
        reds = [f["title"] for f in latest.get("findings", []) if f.get("level") == "red"]
        warns = [f["title"] for f in latest.get("findings", []) if f.get("level") == "warn"]
        parts = ["%s 上次体检是 %s，结论：%s，红灯 %d 条、黄旗 %d 条。"
                 % (latest.get("name") or code, latest.get("check_date"),
                    latest.get("verdict", ""), latest.get("red", 0), latest.get("warn", 0))]
        if reds:
            parts.append("当时红灯是：%s。" % "；".join(reds[:3]))
        if warns:
            parts.append("黄旗：%s。" % "；".join(warns[:2]))
        cmp_ = (latest.get("extra") or {})
        if isinstance(cmp_, str):
            try:
                import json as _json
                cmp_ = _json.loads(cmp_)
            except ValueError:
                cmp_ = {}
        cmp_ = (cmp_ or {}).get("compare") or {}
        if cmp_.get("prev_date"):
            parts.append("它相对更早一次（%s）：新增红旗 %d 条、消失 %d 条。"
                         % (cmp_["prev_date"], len(cmp_.get("new", [])),
                            len(cmp_.get("gone", []))))
        parts.append("要不要现在重新体检一遍？说「体检 %s」。" % code)
        return "".join(parts)

    # ---------- 查验统计（v2.1） ----------
    def kbstats(self):
        if self.demo:
            return "演示模式没有查验记录。真实模式体检/背调/话术分析都会自动存档。"
        try:
            import check_store
            s = check_store.stats(db_path=self.db_path)
            rs = check_store.redflag_stats(db_path=self.db_path)
        except Exception as e:  # noqa: BLE001
            return "读查验统计失败（%s）。" % e
        if not s.get("total_checks"):
            return "查验记录还是空的。体检、背调、话术分析的结果都会自动存档，存了之后我就能帮你复查对比。"
        parts = ["你一共查验过 %d 次、覆盖 %d 个对象，累计发现红灯 %d 条、黄旗 %d 条。"
                 % (s["total_checks"], s.get("products", 0), s["total_reds"], s["total_warns"])]
        for k in s.get("by_kind", []):
            parts.append("%s %d 次；" % (check_store.KIND_LABEL.get(k["kind"], k["kind"]), k["n"]))
        if rs.get("top_talk"):
            t = rs["top_talk"][0]
            parts.append("最常出现的话术是「%s」，出现过 %d 次。" % (t.get("label", ""), t.get("n", 0)))
        if rs.get("worst_products") and rs["worst_products"][0].get("reds"):
            w = rs["worst_products"][0]
            parts.append("红旗最多的是 %s（%s），累计 %d 条。" % (w.get("code"), w.get("name", ""), w["reds"]))
        return "".join(parts)

    def _store_manager(self, code, name, mgr, active, total_scale, five, db_path=None):
        import check_store
        flags = []
        if mgr["任职年限"] is not None and mgr["任职年限"] < 3:
            flags.append({"level": "warn", "title": "从业不满 3 年", "detail": ""})
        if len(active) > 8:
            flags.append({"level": "warn", "title": "一拖多（在管 %d 只）" % len(active), "detail": ""})
        check_store.save_check({
            "kind": "manager", "code": code, "name": name,
            "verdict": ("存在红旗提示，背调后再决定" if flags
                        else "未见明显红旗（历史业绩仍不代表未来）"),
            "findings": flags,
            "extra": {"累计任职": mgr["任职时间"], "在管基金数": len(active),
                      "在管总规模(亿)": round(total_scale, 2)}},
            db_path=db_path)


# ============================================================
# 4. 会话循环 + CLI
# ============================================================


class VoiceSession:
    """语音/文字会话：listen → parse → execute → speak。全可注入便于测试。"""

    def __init__(self, speaker=None, listener=None, executor=None):
        self.speaker = speaker or Speaker()
        self.listener = listener or Listener()
        self.executor = executor or DefaultExecutor()

    def execute(self, cmd):
        """执行已解析的指令，返回播报文本（None 表示退出）。"""
        ex = self.executor
        if cmd.action == "quit":
            return None
        if cmd.action == "help":
            return HELP_TEXT
        if cmd.action == "profile":
            return ex.profile(lambda q: self.listener.listen(q))
        if cmd.action == "wmp":
            return ex.wmp(cmd.code)
        if cmd.action == "route":
            return ex.route(cmd.query)
        if cmd.action == "manager":
            return ex.manager(cmd.code)
        if cmd.action == "checkup":
            return ex.checkup(cmd.code, getattr(ex, "risk_level", None))
        if cmd.action == "talk":
            return ex.talk(cmd.talk_text)
        if cmd.action == "history":
            return ex.history(cmd.code)
        if cmd.action == "kbstats":
            return ex.kbstats()
        return ("没听懂。说「帮助」查看能做什么；最快的用法是把客户经理的原话直接发给我。")

    def run_once(self, text):
        """处理一条输入，返回播报文本（None 表示退出）。"""
        cmd = parse_command(text)
        reply = self.execute(cmd)
        if reply:
            self.speaker.say(reply)
        return reply

    def run(self, greeting=True):
        if greeting:
            self.speaker.say("理财防坑顾问已就绪。把客户经理说的话发给我，我帮你防忽悠；说「帮助」查看全部用法。")
        while True:
            utter = self.listener.listen()
            reply = self.run_once(utter)
            if reply is None:
                self.speaker.say("好的，记住：保本高息、先交钱解冻、转个人账户，一律是骗局。再见。")
                break


def main(argv=None):
    pytext.setup()
    ap = argparse.ArgumentParser(description="理财防坑语音/文字交互")
    ap.add_argument("--text", help="单条输入直接处理（不进入会话）")
    ap.add_argument("--no-tts", action="store_true", help="只打印文字，不发声")
    ap.add_argument("--tts", default="auto", choices=["auto", "pyttsx3", "sapi", "off"])
    ap.add_argument("--stt", default="auto", choices=["auto", "sr", "sapi", "text"])
    ap.add_argument("--demo", action="store_true", help="演示模式：联网动作降级为提示")
    args = ap.parse_args(argv)

    engine = args.tts if not args.no_tts else "off"
    session = VoiceSession(speaker=Speaker(engine), listener=Listener(args.stt),
                           executor=DefaultExecutor(demo=args.demo))
    if args.text:
        session.run_once(args.text)
        return 0
    session.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
