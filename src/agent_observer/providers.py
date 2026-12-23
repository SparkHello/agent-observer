import json
import os
from dataclasses import dataclass, field

import httpx


def object_reply(text):
    if not isinstance(text, str):
        raise ValueError("model returned no text")
    body = text.strip()
    if body.startswith("```") and body.endswith("```"):
        body = body.split("\n", 1)[-1][:-3].strip()
    result = json.loads(body)
    if not isinstance(result, dict):
        raise ValueError("expected a JSON object")
    return result


@dataclass
class Endpoint:
    base_url: str
    model: str
    key_env: str = ""
    key: str = field(default="", repr=False)
    timeout: float = 120

    def __post_init__(self):
        if self.key_env:
            self.key = os.environ[self.key_env]
        if not self.base_url.startswith(("http://", "https://")) or not self.model:
            raise ValueError("invalid model endpoint")

    async def chat(self, role, messages, log, **options):
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        payload = dict(model=self.model, messages=messages, **options)
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(self.base_url.rstrip("/") + "/chat/completions",
                                         headers=headers, json=payload)
        if response.is_error:
            raise RuntimeError(f"{role} HTTP {response.status_code}")
        data = response.json()
        log.add("completion", actor=role, model=data.get("model", self.model),
                request=payload, choices=data.get("choices"), usage=data.get("usage"))
        choice = data["choices"][0]
        if choice.get("finish_reason") in {"length", "content_filter"}:
            raise ValueError(f"{role} incomplete completion: {choice['finish_reason']}")
        return choice["message"]
