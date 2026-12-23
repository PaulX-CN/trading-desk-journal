"""Opt-in, text-only client for the manual Journal coach."""

import http.client
import json
import os
import ssl

import certifi

TEXT = {"type": "string"}


def settings():
    return {"model": os.environ.get("JOURNAL_COACH_MODEL", "").strip(), "max_input_chars": 50000}


def ready():
    return bool(settings()["model"] and os.environ.get("JOURNAL_COACH_KEY", "").strip())


def object_schema(properties):
    return dict(type="object", properties=properties, required=list(properties), additionalProperties=False)


def validate(value, schema):
    if (
        not isinstance(value, dict)
        or set(value) != set(schema["properties"])
        or any(not isinstance(s, str) or not s.strip() for s in value.values())
    ):
        raise ValueError("未收到完整的复盘内容")


def call(task, system, data, schema, max_output_tokens):
    if not ready():
        raise RuntimeError("请先配置日记教练")
    config = settings()
    text = json.dumps(data, ensure_ascii=False, allow_nan=False)
    if len(text) > config["max_input_chars"]:
        raise ValueError("日记内容超出本次分析限制")
    body = dict(
        model=config["model"],
        store=False,
        instructions=system,
        input=text,
        max_output_tokens=max_output_tokens,
        text={"format": dict(type="json_schema", name=task, strict=True, schema=schema)},
    )
    conn = http.client.HTTPSConnection(
        "api.openai.com", timeout=120, context=ssl.create_default_context(cafile=certifi.where())
    )
    try:
        conn.request(
            "POST",
            "/v1/responses",
            json.dumps(body).encode(),
            {
                "Authorization": "Bearer " + os.environ["JOURNAL_COACH_KEY"].strip(),
                "Content-Type": "application/json",
            },
        )
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError
        payload = json.load(response)
        if payload.get("status") != "completed":
            raise ValueError
        result = json.loads(
            "".join(
                t["text"]
                for item in payload["output"]
                for t in item.get("content", [])
                if t.get("type") == "output_text"
            )
        )
        validate(result, schema)
        return result
    except Exception:
        raise RuntimeError("教练请求失败，请检查模型配置与连接") from None
    finally:
        conn.close()
