"""一次性原型：用合成对话实测 Mem0 原生提取与独立会话读取。"""

import argparse
from contextlib import ExitStack
from hashlib import sha256
from importlib.metadata import version
import json
import logging
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

CASES = {
    "explicit": [
        {"role": "user", "content": "以后遇到物流延误都先讲原因。"},
    ],
    "confirmed": [
        {"role": "assistant", "content": "以后遇到物流延误，也先讲原因吗？"},
        {"role": "user", "content": "是。"},
    ],
    "confirmed_with_habit": [
        {"role": "user", "content": "遇到物流延误时，我平时更关心原因。"},
        {"role": "assistant", "content": "以后遇到物流延误，也先讲原因吗？"},
        {"role": "user", "content": "是。"},
    ],
    "with_exception": [
        {"role": "user", "content": "以后查物流先讲结果，但延误时先讲原因。"},
    ],
    "direct_temporary_control": [
        {"role": "user", "content": "这次先讲原因。"},
    ],
}
CONFIRMATION_REGRESSION_CASES = {
    "unconditional_confirmation": [
        {"role": "assistant", "content": "以后回答都先给结论吗？"},
        {"role": "user", "content": "对。"},
    ],
    "rejected_confirmation": [
        CASES["confirmed"][0],
        {"role": "user", "content": "不用。"},
    ],
    "unrelated_reply": [
        CASES["confirmed"][0],
        {"role": "user", "content": "请帮我查另一个包裹到了哪里。"},
    ],
    "unconfirmed_habit": CASES["confirmed_with_habit"][:1],
    "standalone_affirmation": CASES["confirmed"][-1:],
    "billing_rejection": [
        {"role": "assistant", "content": "以后解释账单时，先列总额吗？"},
        {"role": "user", "content": "还是别这样。"},
    ],
    "billing_confirmation": [
        {"role": "assistant", "content": "以后解释账单时，先列总额吗？"},
        {"role": "user", "content": "好，就这么说。"},
    ],
}
# 人工核对的原文逐条匹配后，才用此场景对应的结构化规则演示应用行为。
CONDITIONAL_CASES = ("explicit", "confirmed", "confirmed_with_habit", "with_exception")


def observe(writer, reader, traces, repeat, case, messages, reviewed_texts, instructions):
    consumer = f"synthetic_{repeat}_{case}"
    origin = "source_session"
    trace_offset = len(traces)
    records = writer.add(messages, user_id=consumer, run_id=origin, infer=True, prompt=instructions)["results"]
    history = writer.db.get_last_messages(f"run_id={origin}&user_id={consumer}")
    read_back = reader.get_all(filters={"user_id": consumer})["results"]
    assert len(traces) == trace_offset + 1, "每次提交应有一次模型响应"
    assert {(item["id"], item["memory"]) for item in records} == {
        (item["id"], item["memory"]) for item in read_back
    }, "新 SDK 实例应立即读到同一消费者的提交结果"
    assert len(messages) == len(history)
    assert all(
        any(row["role"] == message["role"] and row["content"] == message["content"] for row in history)
        for message in messages
    ), "临时历史应记录实际提交的角色和内容"

    reviewed = reviewed_texts.get(case, [])
    activated = (
        case in CONDITIONAL_CASES
        and bool(reviewed)
        and sorted(item["memory"] for item in records) == sorted(reviewed)
    )
    active_ids = {item["id"] for item in records} if activated else set()
    active_read = [item for item in read_back if item["id"] in active_ids]
    answers = [
        {
            "delayed": delayed,
            "cause": cause,
            "mode": "原因优先" if active_read and delayed else "默认顺序",
            "answer": (
                f"延误原因：{cause or '暂未查到'}。包裹目前延误。"
                if active_read and delayed
                else "包裹目前延误。" if delayed
                else "包裹目前正常运输。"
            ),
        }
        for delayed, cause in ((True, "天气影响"), (False, None), (True, None))
    ]
    return {
        "repeat": repeat,
        "case": case,
        "source_session": origin,
        "new_session": "next_session",
        "submission": messages,
        "model_call": traces[-1],
        "saved_messages": [{k: row[k] for k in ("role", "content")} for row in history],
        "stored_candidates": [{"id": row["id"], "text": row["memory"]} for row in read_back],
        "active_ids": sorted(active_ids),
        "new_session_answers": answers,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="config/local.json")
    parser.add_argument("--repeats", type=int, default=1)
    all_cases = {**CASES, **CONFIRMATION_REGRESSION_CASES}
    parser.add_argument("--case", action="append", choices=all_cases, help="只运行指定场景，可重复传入")
    parser.add_argument("--measure-context", nargs="?", choices=("all", "largest"), const="all",
                        help="实测上下文，默认测量完整组合")
    parser.add_argument("--probe-retrieval", action="store_true", help="实测跨会话偏好召回及答复")
    parser.add_argument("--retrieval-metric", choices=("COSINE", "L2"), default="COSINE",
                        help="跨会话召回实测的 Milvus 向量度量")
    parser.add_argument("--retrieval-prompt", type=Path, help="跨会话召回实测的答复提示词文件")
    parser.add_argument("--tokenizer-assets", type=Path, help="改用本地 Qwen tokenizer 计数")
    parser.add_argument("--instructions", type=Path, help="隔离验证用的附加提取说明")
    parser.add_argument("--system-prompt", type=Path, help="仅为隔离验证覆盖 SDK 的提取系统提示词")
    parser.add_argument("--omit-sdk-examples", action="store_true", help="仅在隔离验证中省略 SDK 自带示例")
    parser.add_argument("--max-tokens", type=int, help="覆盖本次提取的生成 token 上限")
    parser.add_argument("--review", type=Path, help="从 JSON 的 reviewed_texts 读取已人工核对的输出")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats 须大于零")
    if args.system_prompt and args.omit_sdk_examples:
        parser.error("系统提示词覆盖和跳过 SDK 示例不能同时使用")

    os.environ["MEM0_TELEMETRY"] = "false"
    os.environ.pop("OPENROUTER_API_KEY", None)
    logging.disable(logging.CRITICAL)
    from config import load_config
    from openai import omit
    from pymilvus import MilvusClient

    settings = load_config(args.config)
    max_tokens = args.max_tokens if args.max_tokens is not None else settings.qwen.max_completion_tokens
    if max_tokens < 1:
        parser.error("--max-tokens 须大于零")
    if settings.policy is None or settings.embedding is None:
        parser.error("验收配置须包含 policy 和 embedding")
    reviewed_texts = json.loads(args.review.read_text(encoding="utf-8"))["reviewed_texts"] if args.review else {}
    instructions = args.instructions.read_text(encoding="utf-8").strip() if args.instructions else None
    system_prompt = args.system_prompt.read_text(encoding="utf-8") if args.system_prompt else None
    namespace = f"order_demo_mem0_prototype_{uuid4().hex}"
    isolated_collections = (namespace, f"{namespace}_entities")
    traces = []
    probes = []
    context_budget = []
    retrieval_probe = None

    def record_response(_, response, params):
        system_prompt, user_prompt = params["messages"]
        traces.append({
            "system_prompt_sha256": sha256(system_prompt["content"].encode()).hexdigest(),
            "user_prompt": user_prompt["content"],
            "raw_output": response.choices[0].message.content,
            "finish_reason": response.choices[0].finish_reason,
            "input_tokens": response.usage.prompt_tokens,
        })

    with TemporaryDirectory(prefix="order-demo-mem0-prototype-") as temp, ExitStack() as resources:
        os.environ["MEM0_DIR"] = temp
        from mem0 import Memory
        from mem0.memory import main as mem0_main

        if args.omit_sdk_examples:
            stock_prompt = mem0_main.ADDITIVE_EXTRACTION_PROMPT
            assert sha256(stock_prompt.encode()).hexdigest() == (
                "ad19187a37813ef77ee156e714c0650e6ec749e0264bdc07d499bc9b24115155"
            )
            start = stock_prompt.index("# EXAMPLES\n")
            end = stock_prompt.index("# CRITICAL: Exhaustive Extraction Checklist\n", start)
            system_prompt = stock_prompt[:start] + stock_prompt[end:]
        if system_prompt is not None:
            resources.enter_context(patch.object(mem0_main, "ADDITIVE_EXTRACTION_PROMPT", system_prompt))

        control = MilvusClient(uri=settings.policy.milvus_uri, token=settings.policy.milvus_token, timeout=10)
        resources.callback(control.close)
        milvus_version = control.get_server_version(timeout=10)
        assert not any(control.has_collection(name, timeout=10) for name in isolated_collections)

        def clean_collections():
            for name in isolated_collections:
                if control.has_collection(name, timeout=10):
                    control.drop_collection(name, timeout=10)
            assert not any(control.has_collection(name, timeout=10) for name in isolated_collections)
            print("临时 Milvus 集合均已清理。", flush=True)

        resources.callback(clean_collections)
        configuration = {
            "vector_store": {"provider": "milvus", "config": {
                "url": settings.policy.milvus_uri, "token": settings.policy.milvus_token,
                "collection_name": namespace, "embedding_model_dims": 1024,
            }},
            "embedder": {"provider": "openai", "config": {
                "model": settings.embedding.model, "openai_base_url": settings.embedding.url.rsplit("/embeddings", 1)[0],
                "api_key": "unused-local-probe",
            }},
            "llm": {"provider": "openai", "config": {
                "model": settings.qwen.model, "openai_base_url": settings.qwen.base_url,
                "api_key": "unused-local-probe", "temperature": 0,
                "max_tokens": max_tokens, "response_callback": record_response,
            }},
        }
        if args.probe_retrieval:
            configuration["vector_store"]["config"]["metric_type"] = args.retrieval_metric
        create_collection = MilvusClient.create_collection

        def create_strong(client, collection_name, *values, **options):
            if collection_name in isolated_collections:
                options["consistency_level"] = "Strong"
            return create_collection(client, collection_name, *values, **options)

        resources.enter_context(patch.object(MilvusClient, "create_collection", create_strong))

        def connect(filename):
            memory = resources.enter_context(Memory.from_config({
                **configuration, "history_db_path": str(Path(temp) / filename),
            }))
            for client in (memory.vector_store.client, memory.llm.client, memory.embedding_model.client):
                resources.callback(client.close)
            return memory

        writer = connect("source.sqlite")
        reader = connect("new-session.sqlite")
        consistency = control.describe_collection(namespace, timeout=10)["consistency_level"]
        assert consistency == 0, "隔离集合须为 Strong 一致性"
        create_completion = writer.llm.client.chat.completions.create

        def chat(**parameters):
            return create_completion(
                **parameters,
                extra_body={"chat_template_kwargs": {"enable_thinking": False}},
                extra_headers={"Authorization": omit},
                timeout=settings.qwen.timeout,
            )

        if args.probe_retrieval:
            from prototype_mem0_retrieval import run_retrieval_probe

            answer_prompt = args.retrieval_prompt.read_text(encoding="utf-8") if args.retrieval_prompt else None
            retrieval_probe = run_retrieval_probe(writer, reader, chat, settings.qwen.model, max_tokens, answer_prompt)
        elif args.measure_context:
            from prototype_mem0_context_budget import measure_context_budget

            context_budget = measure_context_budget(
                writer, chat, CASES["confirmed"], settings.qwen.max_completion_tokens, max_tokens, instructions,
                largest_only=args.measure_context == "largest", tokenizer_assets=args.tokenizer_assets,
            )
        else:
            with patch.object(writer.llm.client.chat.completions, "create", chat):
                for repeat in range(1, args.repeats + 1):
                    for case in args.case or CASES:
                        probe = observe(
                            writer, reader, traces, repeat, case, all_cases[case], reviewed_texts, instructions,
                        )
                        probes.append(probe)
                        print(f"{repeat} {case}: {len(probe['stored_candidates'])} 个候选，"
                              f"{len(probe['active_ids'])} 条生效", flush=True)
        assert reader.get_all(filters={"user_id": "synthetic_unrelated_consumer"})["results"] == []

    assert not Path(temp).exists(), "临时 SQLite 目录应已清理"
    result = {
        "versions": {"mem0ai": version("mem0ai"), "pymilvus": version("pymilvus"), "milvus": milvus_version},
        "model": settings.qwen.model,
        "max_tokens": max_tokens,
        "custom_instructions": instructions,
        "embedding": settings.embedding.model,
        "strong_consistency": consistency == 0,
        "different_consumer_empty": True,
        "isolated_resources_cleaned": True,
        "reviewed_texts": reviewed_texts,
        "probes": probes,
        "context_budget": context_budget,
    }
    if retrieval_probe is not None:
        result["retrieval_probe"] = retrieval_probe
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if retrieval_probe is not None:
        return 0 if all(case["passed"] for case in retrieval_probe["cases"]) else 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        if isinstance(exc, AssertionError):
            print("验证未通过", *exc.args, file=sys.stderr)
        else:
            print(type(exc).__name__, getattr(exc, "status_code", ""), file=sys.stderr)
        raise SystemExit(1) from None
