"""隔离原型所用的真实 Qwen 上下文窗口测量。"""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import re
from time import perf_counter

from mem0.exceptions import LLMError
from openai import BadRequestError

CONTEXT_LIMIT = 8192

RECENT = [
    {"role": "user", "content": "我想先看看物流状态和预计到达时间，方便安排取件。"},
    {"role": "assistant", "content": "我会根据当前物流信息说明包裹状态和预计送达时间。"},
    {"role": "user", "content": "我收到的物流通知有时只有状态，没有把延误原因说清楚。"},
    {"role": "assistant", "content": "如果物流服务返回了延误原因，我可以在答复里说明。"},
    {"role": "user", "content": "之前我问的是跨境包裹，这次的问题同样和物流有关。"},
    {"role": "assistant", "content": "我会查看对应包裹的最新运输进度和物流状态信息。"},
    {"role": "user", "content": "预计送达时间对我也有帮助，我想用它安排今天的事情。"},
    {"role": "assistant", "content": "预计时间会随物流进度更新，可以在查询包裹状态时一并查看。"},
    {"role": "user", "content": "遇到物流延误时，我平时更关心原因。"},
    {"role": "assistant", "content": "我理解。物流原因和预计时间是两类不同的信息。"},
]

MEMORIES = [
    "该用户希望在查询物流时看到包裹状态和预计到达时间。",
    "该用户希望跨境包裹的预计送达时间优先展示。",
    "该用户要求物流状态答复标注最近一次物流更新的时间。",
    "该用户希望预计送达时间统一显示为北京时间。",
    "该用户偏好把运输中和待签收的状态分别说明。",
    "该用户希望查看物流状态时保留来源提供的描述。",
    "该用户希望在数据可用时展示包裹的当前运输阶段。",
    "该用户希望预计送达时间按日期和时间顺序呈现。",
    "该用户希望看到跨境包裹的最后一次物流更新地点。",
    "该用户偏好先查看包裹状态，再查看详细物流进度。",
]


class PromptsCaptured(Exception):
    """在发出模型请求前停止一次 SDK 原生提取。"""


def capture_prompt(writer, case, messages, user_id, history_count, memory_count, instructions):
    from unittest.mock import patch

    run_id = "source_session"
    captured = {}
    if history_count:
        writer.db.save_messages(RECENT[:history_count], f"run_id={run_id}&user_id={user_id}")
    if memory_count:
        writer.add([
            {"role": "user", "content": memory} for memory in MEMORIES[:memory_count]
        ], user_id=user_id, run_id=run_id, infer=False)

    def capture(**params):
        captured.update(params)
        raise PromptsCaptured

    with patch.object(writer.llm.client.chat.completions, "create", capture):
        try:
            writer.add(messages, user_id=user_id, run_id=run_id, infer=True, prompt=instructions)
        except LLMError as exc:
            if not isinstance(exc.__cause__, PromptsCaptured):
                raise
        else:
            raise AssertionError("没有捕获原生提取提示词")

    user_prompt = captured["messages"][-1]["content"]
    sections = dict(re.findall(r"(?ms)^## ([^\n]+)\n(.*?)(?=^## |^# Output:|\Z)", user_prompt))
    actual_history = sections["Last k Messages"].strip().splitlines()
    actual_memories = json.loads(sections["Existing Memories"].strip())
    assert len(actual_history) == history_count, "实际进入提示的历史消息条数不符"
    assert len(actual_memories) == memory_count, "实际进入提示的已有记忆条数不符"
    return {
        "case": case,
        "recent_message_count": len(actual_history),
        "existing_memory_count": len(actual_memories),
        "user_prompt": user_prompt,
        "system_prompt_sha256": sha256(captured["messages"][0]["content"].encode()).hexdigest(),
        "request": captured,
    }


def measure_qwen(chat, case, output_tokens):
    request = {**case["request"], "max_tokens": output_tokens}
    started = perf_counter()
    raw_output = finish_reason = None
    try:
        response = chat(**request)
        input_tokens = response.usage.prompt_tokens
        raw_output = response.choices[0].message.content
        finish_reason = response.choices[0].finish_reason
        status, error = 200, None
    except BadRequestError as exc:
        error = exc.body
        if isinstance(error, dict):
            error = error.get("error", error)
        if isinstance(error, dict):
            error = error.get("message", "")
        match = re.search(r"request has (\d+) input tokens|\((\d+) in the messages", str(error))
        if match is None:
            raise
        input_tokens = int(match.group(1) or match.group(2))
        status = 400
    row = {
        **{key: value for key, value in case.items() if key != "request"},
        "requested_output_tokens": output_tokens,
        "input_tokens": input_tokens,
        "remaining_tokens": CONTEXT_LIMIT - input_tokens,
        "http_status": status,
        "validation_message": error,
        "raw_output": raw_output,
        "finish_reason": finish_reason,
        "seconds": round(perf_counter() - started, 3),
    }
    print(f"{row['case']}: {input_tokens} 输入 token，余量 {row['remaining_tokens']}，"
          f"请求输出 {output_tokens}，HTTP {status}", flush=True)
    return row


def local_qwen_counter(assets):
    from jinja2 import Environment
    from mem0.configs.prompts import ADDITIVE_EXTRACTION_PROMPT
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(assets / "tokenizer.json"))
    config = json.loads((assets / "tokenizer_config.json").read_text(encoding="utf-8"))
    template = Environment(trim_blocks=True, lstrip_blocks=True).from_string(config["chat_template"])

    def count(messages):
        prompt = template.render(messages=messages, add_generation_prompt=True, enable_thinking=False)
        return len(tokenizer.encode(prompt, add_special_tokens=False).ids)

    reference_path = Path(__file__).resolve().parents[1] / "evidence/mem0-conversation-memory-prototype.json"
    reference = json.loads(reference_path.read_text(encoding="utf-8"))
    model_call = reference["runs"][0]["probes"][0]["model_call"]
    assert sha256(ADDITIVE_EXTRACTION_PROMPT.encode()).hexdigest() == model_call["system_prompt_sha256"]
    reference_tokens = count([
        {"role": "system", "content": ADDITIVE_EXTRACTION_PROMPT},
        {"role": "user", "content": model_call["user_prompt"]},
    ])
    assert reference_tokens == reference["reported_context_error"]["input_tokens"]

    def measure(_, case, output_tokens):
        input_tokens = count(case["request"]["messages"])
        remaining = CONTEXT_LIMIT - input_tokens
        print(f"{case['case']}: {input_tokens} 输入 token，余量 {remaining}，离线计数", flush=True)
        return {
            **{key: value for key, value in case.items() if key != "request"},
            "requested_output_tokens": output_tokens,
            "input_tokens": input_tokens,
            "remaining_tokens": remaining,
            "method": "local_qwen3_tokenizer_calibrated_against_8012_server_tokens",
        }

    return measure


def measure_context_budget(writer, chat, submission, configured_output_tokens, probe_output_tokens,
                           instructions=None, *, largest_only=False, tokenizer_assets=None):
    matrix = [
        ("empty_context", 0, 0),
        ("history_only", 4, 0),
        ("memory_only", 0, 3),
        ("history_and_memory", 4, 3),
        ("ten_messages_and_memories", 10, 10),
    ]
    cases = matrix[-1:] if largest_only else matrix
    prompts = [
        capture_prompt(writer, name, submission, f"budget_{name}", history, memories, instructions)
        for name, history, memories in cases
    ]
    if tokenizer_assets is not None:
        count = local_qwen_counter(tokenizer_assets)
        return [count(chat, case, configured_output_tokens) for case in prompts]
    if largest_only:
        return [measure_qwen(chat, prompts[0], probe_output_tokens)]

    with ThreadPoolExecutor(max_workers=3) as executor:
        counts = [executor.submit(measure_qwen, chat, case, configured_output_tokens) for case in prompts]
        controls = []
        if probe_output_tokens != configured_output_tokens:
            controls = [executor.submit(measure_qwen, chat, prompts[index], probe_output_tokens) for index in (0, 3)]
        rows = [future.result() for future in counts + controls]
    if controls:
        assert rows[0]["input_tokens"] == rows[5]["input_tokens"], "不同输出上限下的输入 token 不一致"
    return rows
