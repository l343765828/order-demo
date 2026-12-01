"""从混合请求中移除下线的详略分句，保留其余业务原话。"""

import re

# 指令以分句边界或并列连接词开始，以当前分句结束。引用中的请求不参与匹配。
_START = r"(?:(?:^|(?<=[，,。；;！？!?\n]))\s*(?:顺便|并且|同时)?|(?:顺便|并且|同时))\s*(?:也?请你?)?\s*(?:帮我|麻烦你)?\s*"
_END = r"\s*(?=$|[，,。；;！？!?\n])"
_STYLE = r"(?:简短|简洁|简要|精简|简明|简略|详细|详尽|逐项|分项)"
_ANSWER = r"(?:方式|一点|地)?(?:回答|回复|答复|说明)"
_KEY = r"(?:我的)?(?:(?:订单状态|订单)?(?:答复|回答|回复)(?:详略)?(?:偏好)?|(?:长期)?(?:详略)?偏好)"
_LIST = re.compile(_START + r"(?:(?:查看|列出|显示|告诉我|查询)(?:一下)?(?:我(?:的|保存的)?|当前)?(?:长期)?偏好(?:是什么|有哪些)?|我(?:现在)?(?:有|保存了)哪些(?:长期)?偏好)" + _END)
_SET = re.compile(
    _START + r"(?:(?:记住|记下|保存)\s*[，,：:]?\s*(?:我希望|我想要)?\s*(?:以后|从今以后|今后|长期)?\s*(?:都)?(?:用中文|用)?\s*"
    rf"|(?:把|将)?{_KEY}(?:更正|修改|更新|改|设置|设)(?:为|成)|(?:更正|修改|更新|设置){_KEY}(?:为|成))\s*"
    + _STYLE + _ANSWER + _END
)
_DELETE = re.compile(_START + rf"(?:忘掉|忘记|删除|清除|移除)(?:一下)?{_KEY}" + _END)
_TURN = r"(?:这次|本次|本轮|这轮|当次|这回|这一单)"
_FUTURE = r"(?:以后|今后|从今以后|往后|日后|下(?:一)?(?:回|次)|将来|每次)"
_STATUS_TOPIC = r"(?:查单|查(?:一下|下|看|询)?(?:我的|一下)?订单|问(?:一下|我的)?订单|订单(?:的)?状态)"
_TEMPORARY = re.compile(_START + rf"(?:(?:{_TURN}|只要)\s*(?:请|帮我)?\s*)?(?:用)?\s*" + _STYLE + _ANSWER + _END)
_TURN_SHORT = re.compile(_START + _TURN + _STYLE + r"(?:些|点|一点)" + _END)
_TURN_ONE_SENTENCE = re.compile(_START + _TURN + r"(?:请)?(?:用|说)一句话(?:回答|回复|就好|就行|即可)" + _END)
_FUTURE_ORDER = re.compile(_START + _FUTURE + _STATUS_TOPIC + r"(?:都|就)?(?:用)?" + _STYLE
                           + r"(?:些|点|一点)?(?:回答|回复|答复)?" + _END)
_PASSIVE = re.compile(_START + r"我(?:平时|通常|一般)?(?:更)?(?:喜欢|习惯|偏好)(?:比较)?" + _STYLE + r"(?:的)?" + _ANSWER + _END)
_NON_DIRECTIVE = re.compile(
    r"举(?:个|一个)?例|(?:这|那)?只(?:是|作为)(?:个|一个)?(?:示例|例子|假设)|比如|比方说|例如|假[设如]|如果我说|"
    r"(?:别人|有人|同事|朋友|客服|他|她|他们)(?:刚才|之前|曾经)?(?:说|问|提到|告诉)|原话|引用|转述|"
    r"不(?:是|在)下指令|不是在下指令|(?:不要|不用|别)(?:真的|实际|帮我)?(?:记住|删除|保存|忘记)"
)


# 忽略已经下线的完整详略分句，返回剩余业务文本。
def ignore_retired_detail(current: str, quoted_text: re.Pattern[str]) -> str:

    # region 遮盖引用并保留原文位置，转述、举例或否定时交给业务意图判断
    unquoted = quoted_text.sub(lambda quote: "\0" * len(quote[0]), current)
    if _NON_DIRECTIVE.search(unquoted) is not None:

        # region 引用或转述以外的语境表明不是独立指令，保留原文
        return current
        # endregion

    # endregion

    # region 按原有已知句式分离已下线的指令，保留业务分句
    commands = [match.span() for pattern in (_LIST, _SET, _DELETE, _FUTURE_ORDER)
                for match in pattern.finditer(unquoted)]
    formatting = [match.span() for pattern in (_TEMPORARY, _TURN_SHORT, _TURN_ONE_SENTENCE, _PASSIVE)
                  for match in pattern.finditer(unquoted)
                  if not any(start <= match.start() < end for start, end in commands)]
    business = current
    for start, end in sorted(set(commands + formatting), reverse=True):
        business = business[:start] + business[end:].lstrip("，,。；;！？!?\n ")
    return business.strip().strip("，,；;").strip() if commands or formatting else current
    # endregion
