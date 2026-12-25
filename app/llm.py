"""The two AI engines. Ollama runs on this server. Claude is Anthropic's hosted model: it is used only when
the server has an API key and the case records consent to send content off this server."""
import base64
import http.client
import json
import os
import time
import urllib.request

CONTEXT_TOKENS = 8192


class LLMError(RuntimeError):
    """The model could not answer. The message is safe to show."""


class Ollama:
    engine, vision, chunk_bytes = "local", False, None

    def __init__(self, url: str, model: str):
        self.url, self.name = url.rstrip("/"), model

    @classmethod
    def from_env(cls):
        url = os.environ.get("OLLAMA_URL")
        return cls(url, os.environ.get("AI_MODEL") or "qwen2.5:7b") if url else None

    def has_model(self) -> bool:
        try:
            with urllib.request.urlopen(f"{self.url}/api/tags", timeout=10) as response:
                return any(m["name"] == self.name for m in json.load(response)["models"])
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
            raise LLMError("The model service is not reachable.")

    def pull(self, progress) -> None:
        """Downloads the model, calling progress(percent) as each file arrives."""
        request = urllib.request.Request(f"{self.url}/api/pull",
                                         data=json.dumps({"model": self.name}).encode(),
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=900) as response:
                for line in response:
                    step = json.loads(line)
                    if "error" in step:
                        raise LLMError(f"The download failed: {step['error']}")
                    if step.get("total"):
                        progress(int(step.get("completed", 0) * 100 / step["total"]))
                    if step.get("status") == "success":
                        return
        except (OSError, http.client.HTTPException, ValueError):
            raise LLMError("The download was interrupted. Start Phoenix again to resume it.")
        raise LLMError("The download did not finish. Start Phoenix again to resume it.")

    def ask(self, system: str, user: str, schema: dict) -> dict:
        body = {"model": self.name, "stream": False, "format": schema,
                "options": {"temperature": 0, "num_ctx": CONTEXT_TOKENS},
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user}]}
        request = urllib.request.Request(f"{self.url}/api/chat", data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=900) as response:
                return json.loads(json.load(response)["message"]["content"])
        except urllib.error.HTTPError as error:
            hint = " Has the model been downloaded?" if error.code == 404 else ""
            raise LLMError(f"The model service refused the request ({error.code}).{hint}")
        except (OSError, http.client.HTTPException):
            raise LLMError("The model service is not reachable or timed out.")
        except (ValueError, KeyError, TypeError):
            raise LLMError("The model's answer could not be read.")


def _closed(schema):
    """Claude's structured output requires every object to refuse extra fields."""
    if isinstance(schema, dict):
        out = {key: _closed(value) for key, value in schema.items()}
        if out.get("type") == "object":
            out["additionalProperties"] = False
        return out
    return schema


class Claude:
    engine, vision, chunk_bytes = "claude", True, 40000

    def __init__(self, key: str, model: str):
        self.key, self.name, self.url = key, model, "https://api.anthropic.com"

    @classmethod
    def from_env(cls, variable="CLAUDE_READ_MODEL", default="claude-haiku-5-5"):
        """The model that reads the messages: the cheapest one, because that is where the volume is."""
        key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
        return cls(key, os.environ.get(variable) or default) if key else None

    @classmethod
    def writer_from_env(cls):
        """The model that writes the report from confirmed findings, and the optional deeper reader."""
        return cls.from_env("CLAUDE_MODEL", "claude-sonnet-5-6")

    def ask(self, system: str, user: str, schema: dict, attachments=()) -> dict:
        content = [{"type": "text", "text": user}]
        for message_id, mime, data in attachments:
            content.append({"type": "text", "text": f"The file sent with MSG-{message_id:06d}:"})
            content.append({"type": "document" if mime == "application/pdf" else "image", "source": {
                "type": "base64", "media_type": mime, "data": base64.b64encode(data).decode()}})
        body = json.dumps({"model": self.name, "max_tokens": 16000, "system": system,
                           "messages": [{"role": "user", "content": content}],
                           "output_config": {"format": {"type": "json_schema", "schema": _closed(schema)}}})
        request = urllib.request.Request(f"{self.url}/v1/messages", data=body.encode(), headers={
            "Content-Type": "application/json", "x-api-key": self.key, "anthropic-version": "2023-06-01"})
        for attempt in range(4):
            try:
                with urllib.request.urlopen(request, timeout=600) as response:
                    reply = json.load(response)
                break
            except urllib.error.HTTPError as error:
                if error.code in (429, 500, 529) and attempt < 3:
                    wait = error.headers.get("retry-after", "")
                    time.sleep(min(int(wait), 60) if wait.isdigit() else 5 * (attempt + 1))
                    continue
                hint = {401: " Check the API key.", 404: " Check CLAUDE_MODEL.",
                        429: " The account's rate or spend limit was reached."}.get(error.code, "")
                raise LLMError(f"Claude refused the request ({error.code}).{hint}")
            except (OSError, http.client.HTTPException):
                raise LLMError("Claude is not reachable. Check the internet connection of this server.")
            except ValueError:
                raise LLMError("Claude's answer could not be read.")
        if reply.get("stop_reason") in ("max_tokens", "refusal"):
            raise LLMError(f"Claude did not finish this part ({reply['stop_reason']}).")
        try:
            return json.loads("".join(b["text"] for b in reply["content"] if b["type"] == "text"))
        except (ValueError, KeyError, TypeError):
            raise LLMError("Claude's answer could not be read.")
