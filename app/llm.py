"""Client for a model served by Ollama on the same server. No chat text goes anywhere else."""
import http.client
import json
import os
import urllib.request

CONTEXT_TOKENS = 8192


class LLMError(RuntimeError):
    """The model could not answer. The message is safe to show."""


class Ollama:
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
