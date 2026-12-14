"""可选 AI 增强客户端（兼容 DeepSeek / OpenAI / 本地 Ollama 等标准 Chat Completions 接口）。"""

from __future__ import annotations

import json
import os
from http.client import HTTPException
from urllib.parse import urlsplit
import urllib.request
from dataclasses import dataclass


@dataclass(frozen=True)
class AIConfig:
    """OpenAI 兼容接口配置。"""

    api_key: str = ""
    base_url: str = "https://api.deepseek.com/v1"
    model: str = "deepseek-chat"

    @classmethod
    def from_env_or_dict(cls, raw: dict | None = None) -> AIConfig:
        if raw is not None and not isinstance(raw, dict):
            return cls()
        raw = raw or {}
        # 面板自带凭据时才使用面板端点，服务端凭据始终跟随服务端配置。
        api_key = str(raw.get("api_key") or raw.get("apiKey") or "").strip()
        if api_key:
            base_url = raw.get("base_url") or raw.get("baseUrl")
            model = raw.get("model")
        else:
            api_key = os.environ.get("PINEYE_API_KEY", "").strip()
            base_url = os.environ.get("PINEYE_BASE_URL")
            model = os.environ.get("PINEYE_MODEL")
        base_url = str(base_url or "https://api.deepseek.com/v1").strip().rstrip("/")
        model = str(model or "deepseek-chat").strip()
        return cls(api_key=api_key, base_url=base_url, model=model)

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)


def request_ai_advice(system_prompt: str, user_prompt: str, config: AIConfig, timeout: int = 30) -> str:
    """调用兼容 OpenAI 的接口生成中文工程建议；未配置 Key 时返回空字符串。"""
    if not config.enabled:
        return ""

    endpoint = config.base_url if config.base_url.endswith("/chat/completions") else f"{config.base_url}/chat/completions"
    payload = {
        "model": config.model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    try:
        url = urlsplit(endpoint)
        if url.scheme not in {"http", "https"} or not url.hostname:
            raise ValueError("模型地址必须包含 HTTP(S) 协议和主机名")
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {config.api_key}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        choices = body.get("choices") if isinstance(body, dict) else None
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ValueError("缺少模型候选结果")
        message = choices[0].get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise ValueError("缺少可读的模型回复")
        return content.strip()
    except (OSError, HTTPException, ValueError, OverflowError) as exc:
        # 避免把带凭据的请求头、URL 或响应内容带入报告。
        return f"[AI 增强调用失败，已保留确定性检查结果] {type(exc).__name__}，请检查模型地址、连接和回复格式。"
