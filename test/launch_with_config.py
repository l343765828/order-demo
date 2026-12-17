"""使用隔离配置在子进程中运行应用入口。"""

import json
import runpy
import sys
from enum import StrEnum
from pathlib import Path
from unittest.mock import patch


class CaptureEvent(StrEnum):
    INTENT = "intent_model_response"
    ORDER_PREFERENCE = "order_preference_model_response"


def application_command(module: str, config_path: Path, *app_args: str) -> list[str]:
    return [sys.executable, str(Path(__file__).resolve()), module, str(config_path), *app_args]


def use_isolated_config(config_path: str | Path):
    return patch("config.DEFAULT_PATH", Path(config_path))


def capture_schema_responses(event, *schemas):
    from utils import qwen_client
    from utils.events import log_event

    create_client = qwen_client.create_qwen_client
    by_name = {
        (schema.model_json_schema().get("title", schema.__name__), frozenset(schema.model_fields)): schema
        for schema in schemas
    }

    def capture(response):
        payload = json.loads(response.request.content)
        contract = payload.get("response_format", {}).get("json_schema", {})
        schema = by_name.get((contract.get("name"), frozenset(contract.get("schema", {}).get("properties", {}))))
        if schema is None or not response.is_success:
            return
        response.read()
        choices = response.json().get("choices", [])
        raw = choices[0]["message"].get("content") if choices else None
        try:
            schema.model_validate_json(raw)
        except ValueError:
            log_event(event.value, raw=raw, valid=False, schema=schema.__name__)
        else:
            log_event(event.value, raw=raw, valid=True, schema=schema.__name__)

    def create(config, *, http_client):
        http_client.event_hooks["response"].append(capture)
        return create_client(config, http_client=http_client)

    qwen_client.create_qwen_client = create


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    launcher, module, config_path, *app_args = sys.argv
    if module == "cli" and app_args[:1] == ["--capture-intent-model"]:
        from model.refund.intent import IntentDecision

        capture_schema_responses(CaptureEvent.INTENT, IntentDecision)
        app_args = app_args[1:]
    sys.argv = [launcher, *app_args]
    with use_isolated_config(config_path):
        runpy.run_module(module, run_name="__main__", alter_sys=True)
