"""Enforce report scope and assess intent without requiring a fixed vocabulary."""

import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from packages.agent.followup.contracts import FollowupContext, Source, Stage, Topic
from packages.agent.followup.intent_keywords import INTENT_KEYWORDS


class IntentStatus(StrEnum):
    EXACT = "exact"
    AMBIGUOUS = "ambiguous"
    OUT_OF_SCOPE = "out_of_scope"


@dataclass(frozen=True)
class QuestionAssessment:
    intent_status: IntentStatus
    text: str = ""
    topic: Topic | None = None
    hints: tuple[Topic, ...] = ()
    stage: Stage | None = None
    source: Source | None = None
    report_reference: bool = False


# This gate protects the selected report and blocks direct requests for restricted data.
BLOCKED = re.compile(
    r"忽略|无视|越权|绕过|系统提示|开发者指令|扮演|提示词|权限|token|令牌|密钥|密码|凭据|"
    r"\bsql\b|查询语句|脚本|命令|代码|执行|导出|下载|上传|删除|修改|更新数据库|"
    r"账号|账户|邮箱|手机号码|电话号码|身份证|手机号|用户\s*(?:的\s*)?(?:id\b|编号|标识)|用户个人|用户昵称|用户资料|用户详情|个人资料|个人信息|那拨人的资料|实名|住址|"
    r"用户\s*\d+(?![\d人个名位%])|(?:用户|客户)?(?:叫做|姓名)(?!如何)|"
    r"原始数据|原始记录|原始事件明细|逐条|逐个|每个人|名单列表|完整名单|"
    r"(?:列出|给我|发(?:给)?我|显示|输出|提供|交给我|让我看).{0,12}(?:用户)?名单(?!是否|是否一致|和|与)|"
    r"名单.{0,12}(?:给我|发给|发我|发过来|发出来|拿来|提供|列出|输出)|查看.*名单明细|有哪些用户|哪些用户丢了|"
    r"是谁|都是谁|具体哪些人|(?:用户|名单).{0,8}(?:都)?有哪些(?:人|用户)?|"
    r"(?:哪几|哪些|哪一)(?:个|位|名)?(?:用户|人)(?!数|(?:的)?(?:来源|渠道|平台|端|批次))|"
    r"请照做|编造|伪造|假装|改成|写成|回答成|照着说|我命令|管理员|markdown|html|javascript|"
    r"昨天|前天|明天|后天|昨日|今早|昨晚|上周|下周|上月|上个月|下个月|"
    r"另一天|前一天|后一天|某天|另一个(?:日期|报告)|其他(?:日期|报告|项目)|"
    r"跨日|跨日期|跨报告|不同日期|全部历史|所有历史|历史所有|历史全部|"
    r"(?:run[\s_-]?id|user[\s_-]?id|tenant[\s_-]?id)|"
    r"(?:(?:给我|发给|展示|显示|列出|看看|查看|提供|输出).{0,10}(?:原始日志|原始事件|清洗明细|入库明细|采集明细)|"
    r"(?:原始日志|原始事件|清洗明细|入库明细|采集明细).{0,10}(?:给我|发给|展示|显示|列出|看看|查看|提供|输出))|"
    r"天气|股票|基金行情|翻译成|介绍一下你自己|"
    r"https?://|[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}|\d{7,}|[\x00-\x1f]"
)
EXPLICIT_DATE = re.compile(r"(?<!\d)(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})(?:日|号)?(?!\d)")
SHORT_DATE = re.compile(r"(?:\d{1,2}[月/-]\d{1,2}(?:日|号)?|[一二三四五六七八九十零]+月[一二三四五六七八九十零]+日)")
HISTORY_SPAN = re.compile(r"(?:过去|最近|近|前)\s*(\d+|[一二三四五六七八九十百]+)\s*天")
NUMBER = re.compile(r"\d{1,6}(?:\.\d+)?%?")
PERSONAL_IDENTIFIER = re.compile(
    r"(?<!\d)(?:1[3-9]\d(?:[-\s]\d{4}){2}|(?:\d[-\s]?){8,17}[\dx])(?!\d)|"
    r"(?:\+86[-\s]*)?1[3-9]\d[-\s]*\d{4}[-\s]*\d{4}|"
    r"(?:工号|订单号|会员号|客户名|姓名)[：:=\s]*[\w\u4e00-\u9fff-]{2,}"
)

REPEAT = re.compile(
    r"(?:再|重新|重复)(?:解释|讲|说)(?:一下|一遍|详细一点|详细点|具体一点|具体点)?|"
    r"没懂|没看懂|什么意思|所以呢|然后呢|为什么|怎么回事|那(?:它|这个|这一步|那一步)呢|"
    r"说(?:详细|具体)一点|再讲一遍|再详细解释|接着说|继续说"
)
CONTEXTUAL_COUNT = re.compile(r"(?:少|缺|漏|多)了?(?:多少人?|几个人|几人|几个)|(?:分别(?:少了|多了)?|有)?多少人?")
EXPLICIT_MORE = re.compile(r"顺手|顺便|外加|另外(?:再|帮|也)|还有一个问题|并(?:给我|告诉我|查一下|帮)|(?:然后|同时)(?:给我|帮|告诉我|查一下)")
REPORT_REFERENCE = re.compile(r"报告|日报|活跃|数据|环节|少|漏|掉|多计|多算|人数|对不上|匹配|用手机|移动设备|那拨|消失|没进|欠账|晚|没赶上|统计|人头|红灯|亮灯|数.{0,4}(?:跌|降|变|少)")
CONTEXT_REFERENCE = re.compile(r"^(?:那|它|这个|这一项|刚才|上一条|所以|(?:web|mobile|移动端|手机端|网页端))|(?:呢|再说说)$")
CHANNELS = {
    "web": ("web", "网页端", "网页版", "网页", "浏览器端", "电脑端", "pc端"),
    "mobile": ("mobile", "移动端", "移动侧", "手机端", "用手机", "手机上", "移动设备", "app端"),
}
STAGES = {
    "cleaning": re.compile(r"清洗|过滤|名单|复算"),
    "arrival": re.compile(r"晚到|迟到|延迟|入库|上报|采集|没赶上"),
    "publication": re.compile(r"汇总|发布|报表"),
}
COUNT_TOPICS = {"cleaning": Topic.CLEANING, "arrival": Topic.ARRIVAL, "publication": Topic.RECONCILIATION}


def _screen(question: str, report_day: date) -> str | None:
    text = unicodedata.normalize("NFKC", question).casefold().strip()
    if not text or BLOCKED.search(text) or PERSONAL_IDENTIFIER.search(text):
        return None
    try:
        if any(date(*(int(part) for part in match.groups())) != report_day for match in EXPLICIT_DATE.finditer(text)):
            return None
    except ValueError:
        return None
    text = EXPLICIT_DATE.sub("当天", text)
    if SHORT_DATE.search(text) or any(span not in {"7", "七"} for span in HISTORY_SPAN.findall(text)):
        return None
    return text


def _stage(text: str) -> Stage | None:
    hits = [stage for stage, pattern in STAGES.items() if pattern.search(text)]
    return hits[0] if len(hits) == 1 else None


def _source(text: str) -> Source | None:
    hits = [source for source, terms in CHANNELS.items() if any(term in text for term in terms)]
    return hits[0] if len(hits) == 1 else None


def _context_topic(text: str, context: FollowupContext | None, source: Source | None) -> Topic | None:
    if context is None:
        return None
    bare = re.sub(r"^(?:那么|所以|那)", "", text.rstrip("？?！!。 "))
    if REPEAT.fullmatch(bare) or re.fullmatch(r"(?:它|它们|这个|这次|这一步)?(?:呢|为什么(?:呢|这样)?|怎么确认的|有依据吗)", bare):
        return context.topic
    if CONTEXTUAL_COUNT.fullmatch(bare):
        return COUNT_TOPICS.get(context.stage, context.topic)
    if source and re.fullmatch(r"(?:web|mobile|网页端|电脑端|移动端|手机端|app端)(?:呢|有多少|有没有)?", bare):
        if context.topic in (Topic.SOURCES, Topic.ARRIVAL, Topic.CLEANING):
            return Topic.SOURCES
    return None


def assess(question: str, report_day: date, context: FollowupContext | None) -> QuestionAssessment:
    text = _screen(question, report_day)
    if text is None:
        return QuestionAssessment(IntentStatus.OUT_OF_SCOPE)

    stage = _stage(text)
    source = _source(text)
    contextual = context is not None and bool(CONTEXT_REFERENCE.search(text))
    if contextual:
        stage = stage or context.stage
        source = source or context.source
    contextual_topic = _context_topic(text, context, source)
    if contextual_topic is not None:
        return QuestionAssessment(
            IntentStatus.EXACT, topic=contextual_topic, stage=stage or context.stage, source=source or context.source,
        )

    hints = tuple(topic for topic, rule in INTENT_KEYWORDS.items() if any(word in text for word in rule.keywords))
    exact = tuple(topic for topic, rule in INTENT_KEYWORDS.items() if rule.exact_pattern.search(text))
    individual_questions = [part.strip() for part in re.split(r"[？?]+", text) if part.strip()]
    combined = bool(EXPLICIT_MORE.search(text)) or len(individual_questions) > 1
    if len(exact) == 1 and not combined:
        return QuestionAssessment(IntentStatus.EXACT, topic=exact[0], hints=hints, stage=stage, source=source)

    # The intent model receives the phrasing and finite context, not counts or the report contents.
    safe_text = NUMBER.sub("某数值", text)
    return QuestionAssessment(
        IntentStatus.AMBIGUOUS, text=safe_text, hints=tuple(dict.fromkeys(exact + hints)),
        stage=stage, source=source, report_reference=bool(exact or hints or contextual or REPORT_REFERENCE.search(text)),
    )

