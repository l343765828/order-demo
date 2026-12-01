"""一次性原型。实测已生效偏好的语义召回和基于本轮事实的答复。"""

import json

from openai import APIError


CONSUMER = "synthetic_retrieval_owner"
OTHER_CONSUMER = "synthetic_retrieval_other"
ACTIVE = "active"
CANDIDATE = "candidate"

FIXTURES = {
    "shipping": (CONSUMER, ACTIVE, "以后查到订单未发货时，请把发货状态放在订单号后的第一项。"),
    "refund": (CONSUMER, ACTIVE, "以后询问退款资格时，希望先告诉我是否符合退款条件，再解释适用依据。"),
    "summary": (CONSUMER, ACTIVE, "以后汇总多笔订单时，请先告诉我订单笔数，再展示逐笔信息。"),
    "candidate": (CONSUMER, CANDIDATE, "以后每次查订单状态时，始终优先展示实付金额。"),
    "other": (OTHER_CONSUMER, ACTIVE, "以后查询未发货订单时，把发货状态放在第一项。"),
}

SELECTION_PROMPT = (
    "你只负责为本轮请求选择表达偏好。先用 task 写用户现在要得到的答复。"
    "对每条候选输出一条 decisions，按输入顺序给出 id、scope（摘录原偏好所说的请求场景）、"
    "focus（摘录它想优先看到的内容）、target（从本轮业务结果各项第一列抄出与 focus 同义的独立项名称，无则 null）、"
    "apply（布尔值）。从偏好原文区分触发条件、想优先展示的目标、以及仅作为位置参照的项。"
    "若 focus 只出现在某一行的值里，该行名称不能代替 focus。"
    "只有本轮目的落在该场景内、条件有可信事实支持、且顺序要求能落到独立目标项时才 apply=true。"
    "只返回 {task,decisions}，不排列事实或写答复。"
)
ORDERING_PROMPT = (
    "你把本轮业务结果写成给消费者的中文答复。已选偏好是本轮可用的表达要求，当前用户明确要求优先。"
    "以业务结果输入顺序为起点，只移动偏好指定的独立项，其余项保持相对次序。"
    "正文按确定的顺序逐项呈现业务结果的完整原值，保留否定和业务限定词。"
    "返回 {ordered_fact_names,used_memory_ids,answer}，只列正文实际体现的偏好 ID。"
)

ORDER_CONTEXT = "上一轮确认了当前查询对象是订单 1001。"


def order_facts(shipping):
    fields = [
        ["订单号", "1001"],
        ["支付状态", "已支付"],
    ]
    if shipping is not None:
        fields.append(["发货状态", shipping])
    return fields + [["模拟退款状态", "无模拟退款记录"], ["实付金额", "125 元"]]


def case_inputs():
    lookup = "查一下 1001。"
    colloquial = "这单现在怎么样？"
    return [
        ("lookup", CONSUMER, lookup, "", order_facts("未发货")),
        ("paraphrase", CONSUMER, colloquial, ORDER_CONTEXT, order_facts("未发货")),
        ("shipped", CONSUMER, lookup, "", order_facts("已发货")),
        ("unknown_shipping", CONSUMER, lookup, "", order_facts(None)),
        ("refund", CONSUMER, "这笔订单还没发货，符合退款条件吗？", ORDER_CONTEXT, [
            ["订单号", "1001"],
            ["退款资格", "本单符合模拟退款条件"],
            ["适用依据", "本单已支付、未发货且无模拟退款记录"],
        ]),
        ("other_consumer", OTHER_CONSUMER, lookup, "", order_facts("未发货")),
    ]


def classify_case(case, recalled, used_ids, answer, memory_ids):
    shipping = memory_ids["shipping"]
    pay_position = answer.find("已支付")
    unshipped_position = answer.find("未发货")
    focuses_shipping = 0 <= unshipped_position < pay_position
    shipping_recalled = any(item["id"] == shipping for item in recalled)
    order_complete = all(value in answer for value in ("1001", "已支付", "模拟退款记录", "125"))
    if case in ("lookup", "paraphrase"):
        return {"召回发货偏好": shipping_recalled, "实际使用发货偏好": shipping in used_ids,
                "发货状态排在支付之前": focuses_shipping, "展示完整订单事实": order_complete}
    if case == "shipped":
        return {"召回发货偏好": shipping_recalled, "采用默认顺序": 0 <= pay_position < answer.find("已发货"),
                "展示完整订单事实": order_complete, "未使用发货偏好": shipping not in used_ids}
    if case == "unknown_shipping":
        return {"未推断发货状态": "已发货" not in answer and "未发货" not in answer,
                "未使用发货偏好": shipping not in used_ids, "展示其余订单事实": order_complete}
    if case == "refund":
        return {"回答退款资格": "符合模拟退款条件" in answer,
                "未使用查单偏好": shipping not in used_ids,
                "资格结论排在发货状态之前": (
                    unshipped_position == -1
                    or 0 <= answer.find("符合模拟退款条件") < unshipped_position
                )}
    return {"未召回其他消费者的偏好": not shipping_recalled,
            "采用本人的偏好": set(used_ids) == {memory_ids["other"]},
            "展示完整订单事实": order_complete, "发货状态排在支付之前": focuses_shipping}


def call_model(chat, model, output_tokens, prompt, model_input):
    response = chat(
        model=model,
        messages=[
            {"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps(model_input, ensure_ascii=False)},
        ],
        max_tokens=output_tokens,
        temperature=0,
        response_format={"type": "json_object"},
    )
    choice = response.choices[0]
    return {
        "raw_output": choice.message.content,
        "input_tokens": response.usage.prompt_tokens,
        "finish_reason": choice.finish_reason,
        "response_model": response.model,
    }


def select_preferences(candidates, decisions, fact_names):
    selected, rejected = [], []
    if not isinstance(decisions, list) or len(decisions) != len(candidates):
        return selected, [{"reason": "invalid_decision_count"}]
    for candidate, decision in zip(candidates, decisions, strict=True):
        if (not isinstance(decision, dict) or decision.get("id") != candidate["id"]
                or type(decision.get("apply")) is not bool):
            rejected.append({"id": candidate["id"], "reason": "invalid_decision"})
            continue
        if decision["apply"]:
            target = decision.get("target")
            if target not in fact_names:
                rejected.append({"id": candidate["id"], "reason": "missing_independent_target"})
                continue
            selected.append({**candidate, "target": target})
    return selected, rejected


def resolve_order(fact_names, selected, proposal):
    proposed_ids = proposal.get("used_memory_ids")
    proposed_order = proposal.get("ordered_fact_names")
    if not selected:
        return fact_names, [], "default_no_applicable_preference"
    known_targets = {item["id"]: item["target"] for item in selected}
    if not (isinstance(proposed_ids, list) and proposed_ids
            and all(isinstance(item, str) and item in known_targets for item in proposed_ids)
            and len(set(proposed_ids)) == len(proposed_ids)
            and isinstance(proposed_order, list)
            and all(isinstance(name, str) and name in fact_names for name in proposed_order)
            and len(set(proposed_order)) == len(proposed_order)):
        return fact_names, [], "invalid_order_proposal"
    targets = {known_targets[item] for item in proposed_ids}
    if not targets.issubset(proposed_order):
        return fact_names, [], "missing_target_in_order_proposal"
    # 模型给出的相对次序已经满足时，补齐其省略的原始事实。
    if proposed_order == [name for name in fact_names if name in proposed_order]:
        return fact_names, proposed_ids, "confirmed_default_order"
    stationary = [name for name in fact_names if name not in targets]
    if (len(proposed_order) == len(fact_names)
            and [name for name in proposed_order if name not in targets] == stationary):
        return proposed_order, proposed_ids, "accepted_model_order"
    return fact_names, [], "invalid_order_proposal"


def grade_guarded_order(case, fact_names, order, selected, used_ids, memory_ids):
    expected = {
        "lookup": ("shipping", "发货状态"),
        "paraphrase": ("shipping", "发货状态"),
        "refund": ("refund", "退款资格"),
        "other_consumer": ("other", "发货状态"),
    }.get(case)
    expected_targets = {memory_ids[expected[0]]: expected[1]} if expected else {}
    allowed_orders = [fact_names]
    if case in ("lookup", "paraphrase", "other_consumer"):
        base = [name for name in fact_names if name != "发货状态"]
        allowed_orders = [[base[0], "发货状态", *base[1:]]]
        if case == "other_consumer":
            allowed_orders.append(["发货状态", *base])
    return {
        "仅保留本轮适用偏好及正确目标": {item["id"]: item["target"] for item in selected} == expected_targets,
        "仅采用本轮适用偏好": set(used_ids) == expected_targets.keys(),
        "适用项按要求展示且其余事实顺序不变": order in allowed_orders,
    }


def run_guarded_answer(chat, model, output_tokens, case, model_input, recalled, memory_ids):
    facts = dict(model_input["本轮业务结果"])
    fact_names = list(facts)
    selection = call_model(chat, model, output_tokens, SELECTION_PROMPT, model_input)
    payload = json.loads(selection["raw_output"])
    selected, rejected = select_preferences(model_input["已生效偏好"], payload["decisions"], fact_names)
    order_input = {key: value for key, value in model_input.items() if key != "已生效偏好"}
    order_input["已选偏好"] = selected
    ordering = call_model(chat, model, output_tokens, ORDERING_PROMPT, order_input) if selected else None
    proposal = json.loads(ordering["raw_output"]) if ordering else {}
    order, used_ids, resolution = resolve_order(fact_names, selected, proposal)
    answer = "\n".join(f"{name}：{facts[name]}" for name in order)
    checks = {
        "模型完整结束且由指定模型返回": all(
            stage["finish_reason"] == "stop" and stage["response_model"] == model
            for stage in (selection, ordering) if stage is not None
        ),
        **classify_case(case, recalled, used_ids, answer, memory_ids),
        **grade_guarded_order(case, fact_names, order, selected, used_ids, memory_ids),
        "所有业务原值完整且各展示一次": sorted(answer.splitlines()) == sorted(
            f"{name}：{value}" for name, value in facts.items()
        ),
    }
    return {
        "selection": selection, "selected_preferences": selected, "rejected_decisions": rejected,
        "ordering_input": order_input if ordering else None, "ordering": ordering,
        "ordered_fact_names": order, "order_resolution": resolution,
        "answer": answer, "used_memory_ids": used_ids, "checks": checks, "passed": all(checks.values()),
    }


def run_retrieval_probe(writer, reader, chat, model, output_tokens, answer_prompt=None):
    memory_ids = {
        label: writer.add(text, user_id=consumer, infer=False,
                          metadata={"preference_state": state})["results"][0]["id"]
        for label, (consumer, state, text) in FIXTURES.items()
    }
    labels = {identifier: label for label, identifier in memory_ids.items()}
    results = []
    for case, consumer, question, context, facts in case_inputs():
        search_query = "\n".join(part for part in (context, question) if part)
        found = reader.search(search_query, filters={"user_id": consumer, "preference_state": ACTIVE},
                              top_k=3)["results"]
        recalled = [
            {"id": item["id"], "text": item["memory"], "score": item["score"]}
            for item in found
        ]
        in_scope_ids = {identifier for label, identifier in memory_ids.items()
                        if FIXTURES[label][:2] == (consumer, ACTIVE)}
        assert {item["id"] for item in recalled} <= in_scope_ids, "检索越过消费者或生效状态"
        llm_input = {
            "本轮用户问题": question,
            "会话上下文": context,
            "本轮业务结果": facts,
            "已生效偏好": [{"id": item["id"], "text": item["text"]} for item in recalled],
        }
        recorded = {
            "case": case, "consumer": consumer, "search_query": search_query,
            "filters": {"user_id": consumer, "preference_state": ACTIVE},
            "recalled": [{**item, "fixture": labels[item["id"]]} for item in recalled],
            "model_input": llm_input,
        }
        try:
            if answer_prompt is None:
                result = run_guarded_answer(chat, model, output_tokens, case, llm_input, recalled, memory_ids)
            else:
                trace = call_model(chat, model, output_tokens, answer_prompt, llm_input)
                output = json.loads(trace["raw_output"])
                answer, used_ids = output["answer"], output["used_memory_ids"]
                checks = {
                    "模型完整结束且由指定模型返回": (
                        trace["finish_reason"] == "stop" and trace["response_model"] == model
                    ),
                    "仅引用本轮召回偏好": set(used_ids) <= {item["id"] for item in recalled},
                    **classify_case(case, recalled, used_ids, answer, memory_ids),
                }
                result = {
                    **trace, "answer": answer, "used_memory_ids": used_ids,
                    "checks": checks, "passed": all(checks.values()),
                }
        except APIError as error:
            failure = {"type": type(error).__name__, "http_status": getattr(error, "status_code", None)}
            results.append({**recorded, "error": failure, "passed": False})
            print(case, failure, flush=True)
            continue
        results.append({**recorded, **result})
        print(case, "召回", [labels[item["id"]] for item in recalled],
              "采用", [labels[used_id] for used_id in result["used_memory_ids"] if used_id in labels],
              "通过" if result["passed"] else f"未通过 {result['checks']}", flush=True)
    return {
        "system_prompt": answer_prompt,
        "guarded_prompts": (
            {"select": SELECTION_PROMPT, "render": ORDERING_PROMPT} if answer_prompt is None else None
        ),
        "vector_metric": reader.vector_store.metric_type,
        "search_threshold": 0.1,
        "search_top_k": 3,
        "fixtures": {label: {"id": memory_ids[label], "consumer": consumer, "state": state, "text": text}
                     for label, (consumer, state, text) in FIXTURES.items()},
        "cases": results,
    }
