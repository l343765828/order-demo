"""使用隔离配置在子进程中运行应用入口。"""

import json
import runpy
import sys
from pathlib import Path


def application_command(module: str, config_path: Path, *app_args: str) -> list[str]:
    return [sys.executable, str(Path(__file__).resolve()), module, str(config_path), *app_args]


def capture_preference_responses():
    from implementations.refund import host
    from model.refund.preference import PreferenceEvent, PreferenceRecognition
    from utils.events import log_event

    create_client = host.create_qwen_client

    def capture(response):
        payload = json.loads(response.request.content)
        schema = payload.get("response_format", {}).get("json_schema", {}).get("name")
        if schema != PreferenceRecognition.__name__ or not response.is_success:
            return
        response.read()
        choices = response.json().get("choices", [])
        raw = choices[0]["message"].get("content") if choices else None
        try:
            PreferenceRecognition.model_validate_json(raw)
        except ValueError:
            log_event(PreferenceEvent.RECOGNITION.value, raw=raw, valid=False)
        else:
            log_event(PreferenceEvent.RECOGNITION.value, raw=raw, valid=True)

    def create(config, *, http_client):
        http_client.event_hooks["response"].append(capture)
        return create_client(config, http_client=http_client)

    host.create_qwen_client = create


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from config import use_config

    launcher, module, config_path, *app_args = sys.argv
    use_config(config_path)
    if module == "cli" and app_args[:1] == ["--capture-preference-model"]:
        capture_preference_responses()
        app_args = app_args[1:]
    sys.argv = [launcher, *app_args]
    runpy.run_module(module, run_name="__main__", alter_sys=True)
