"""Native HTTP adapters for direct, text-only generation."""
import math
from urllib.parse import quote

from provider_transport import ProviderError, classify, http_call, ndjson, read_json, sse

SYSTEM = "Only rewrite the supplied prompt. Do not execute its task or invoke tools."
USAGE_FIELDS = {
    "openai": {
        "prompt_tokens": "input_tokens", "completion_tokens": "output_tokens", "total_tokens": "total_tokens",
        "prompt_cache_hit_tokens": "cache_hit_tokens", "prompt_cache_miss_tokens": "cache_miss_tokens",
    },
    "deepseek": {
        "prompt_tokens": "input_tokens", "completion_tokens": "output_tokens", "total_tokens": "total_tokens",
        "prompt_cache_hit_tokens": "cache_hit_tokens", "prompt_cache_miss_tokens": "cache_miss_tokens",
    },
    "ollama": {"prompt_eval_count": "input_tokens", "eval_count": "output_tokens"},
    "gemini": {
        "promptTokenCount": "input_tokens", "candidatesTokenCount": "output_tokens",
        "thoughtsTokenCount": "thinking_tokens", "cachedContentTokenCount": "cache_hit_tokens",
        "totalTokenCount": "total_tokens",
    },
    "claude": {
        "input_tokens": "input_tokens", "output_tokens": "output_tokens",
        "cache_read_input_tokens": "cache_hit_tokens", "cache_creation_input_tokens": "cache_write_tokens",
    },
}


def tokens(mapping, fields):
    if not isinstance(mapping,dict):
        raise ProviderError(code="response")
    return {target: amount for key, target in fields.items()
            if type(amount := mapping.get(key)) is int and 0 <= amount <= 10**10}


def extract_usage(name, mapping, extra=None):
    used = tokens(mapping or {}, USAGE_FIELDS[name])
    if extra:
        used.update(tokens(extra, {"cached_tokens": "cache_hit_tokens"}))
    return used


def estimate(config, usage):
    if not {"input_tokens","output_tokens","cache_hit_tokens","cache_miss_tokens"} <= usage.keys():
        return None
    if not {"input_price", "output_price"} <= config.keys():
        return None
    cached = usage.get("cache_hit_tokens", 0)
    uncached = usage.get("cache_miss_tokens", usage["input_tokens"] - cached)
    out_tokens = usage["output_tokens"]
    if cached and "cache_price" not in config:
        return None
    if (any(type(v) is not int or v < 0 for v in (usage["input_tokens"], out_tokens, cached, uncached))
            or cached + uncached != usage["input_tokens"]):
        return None
    prices = (config["input_price"], config["output_price"], config.get("cache_price", 0))
    if any(isinstance(p, bool) or not isinstance(p, (int, float)) or not math.isfinite(p) or p < 0 for p in prices):
        return None
    amount = (uncached * prices[0] + cached * prices[2] + out_tokens * prices[1]) / 1_000_000
    if not math.isfinite(amount) or amount < 0:
        return None
    return {"amount": amount, "currency": config.get("currency", "CNY"), "kind": "estimate"}


def result(config, content, usage, model=""):
    if not isinstance(content, str) or not content.strip() or len(content) > 28000:
        raise ProviderError(code="response")
    return {"text":content.strip(), "usage":usage, "provider":config["provider"],"model":model or config.get("model") or "",
            "billing":{"codex":"subscription","antigravity":"subscription","ollama":"local"}.get(config["provider"],"api"),
            "estimate":estimate(config,usage) if config["provider"]=="deepseek" else None}


def first(items):
    return items[0] if isinstance(items,list) and items and isinstance(items[0],dict) else {}


class HttpAdapter:
    def __init__(self, config, key, transport=http_call):
        self.config, self.key, self.transport = config, key, transport
        self.name, self.base = config["provider"], config["endpoint"]

    def headers(self):
        result = {"Content-Type":"application/json", "Accept":"application/json"}
        if self.name == "gemini":
            if not self.key:
                raise ProviderError("请先保存 Gemini API Key。", code="credentials")
            result["x-goog-api-key"] = self.key
        elif self.name == "claude":
            if not self.key:
                raise ProviderError("请先保存 Claude API Key。", code="credentials")
            result.update({"x-api-key":self.key,"anthropic-version":"2023-06-01"})
        elif self.name in ("openai","deepseek"):
            if self.name == "deepseek" and not self.key:
                raise ProviderError("请先保存 DeepSeek API Key。", code="credentials")
            if self.key:
                result["Authorization"] = "Bearer " + self.key
        return result

    def detect(self):
        return {"endpoint":self.base, "billing":"local" if self.name=="ollama" else "api"}

    def list_models(self):
        path = "/api/tags" if self.name == "ollama" else "/models"
        value = self.transport(self.base+path, self.headers(), None, read_json, timeout=20)
        rows = value.get("models" if self.name in ("ollama","gemini") else "data")
        if not isinstance(rows,list):
            raise ProviderError(code="response")
        models = []
        for row in rows[:350]:
            if not isinstance(row,dict):
                continue
            slug = row.get("name") if self.name in ("ollama","gemini") else row.get("id")
            if self.name == "gemini":
                if "generateContent" not in (row.get("supportedGenerationMethods") or []):
                    continue
                if isinstance(slug,str):
                    slug = slug.removeprefix("models/")
            if isinstance(slug,str) and slug and len(slug)<=150:
                effort = row.get("effort") or {}
                modes = effort.get("supported_levels",[]) if isinstance(effort,dict) else []
                models.append({"id":slug,"label":str(row.get("displayName") or row.get("name") or slug)[:150],
                               "efforts":[item for item in modes if item in ("low","high","max")]})
        return models

    def test_connection(self):
        models = self.list_models()
        selected = self.config.get("model")
        if selected and self.name in ("deepseek","ollama") and not any(
                model["id"]==selected or (self.name=="ollama" and model["id"]==selected+":latest") for model in models):
            raise ProviderError(code="model")
        return {"provider":self.name,"status":f"接口可达，返回 {len(models)} 个模型。未发送生成请求。"}

    def request(self, prompt, images=()):
        path,body = self.text_request(prompt)
        if not images:
            return path,body
        if self.name=="openai":
            body["messages"][-1]["content"] = [{"type":"text","text":prompt}, *[
                {"type":"image_url","image_url":{"url":f"data:{image.metadata['mime']};base64,{image.encoded()}"}}
                for image in images]]
        elif self.name=="gemini":
            body["contents"][0]["parts"].extend(
                {"inlineData":{"mimeType":image.metadata["mime"],"data":image.encoded()}} for image in images)
        elif self.name=="claude":
            body["messages"][0]["content"] = [
                {"type":"image","source":{"type":"base64","media_type":image.metadata["mime"],
                                          "data":image.encoded()}} for image in images]
            body["messages"][0]["content"].append({"type":"text","text":prompt})
        elif self.name=="ollama":
            body["images"] = [image.encoded() for image in images]
        else:
            raise ProviderError("当前接口不支持直接看图，请确认仅按文字处理。")
        return path,body

    def text_request(self, prompt):
        model = self.config.get("model")
        if not model:
            raise ProviderError("请先在设置中选定模型。", code="model")
        if self.name in ("openai","deepseek"):
            body = {"model":model,"messages":[{"role":"system","content":SYSTEM},{"role":"user","content":prompt}],
                    "stream":True}
            if self.name=="deepseek":
                body["stream_options"] = {"include_usage":True}
                mode = self.config.get("thinking","default")
                if mode!="default":
                    body["thinking"] = {"type":mode}
                if mode!="disabled" and self.config.get("effort"):
                    body["reasoning_effort"] = self.config["effort"]
            return "/chat/completions",body
        if self.name=="gemini":
            return "/models/"+quote(model,safe="")+":streamGenerateContent?alt=sse", {
                "systemInstruction":{"parts":[{"text":SYSTEM}]},
                "contents":[{"parts":[{"text":prompt}]}],
                "generationConfig":{"maxOutputTokens":4096}}
        if self.name=="claude":
            return "/messages",{"model":model,"system":SYSTEM,"messages":[{"role":"user","content":prompt}],
                                "max_tokens":4096,"stream":True}
        return "/api/generate",{"model":model,"system":SYSTEM,"prompt":prompt,"stream":True,
                                "options":{"num_predict":4096}}

    def generate(self, prompt, *, on_event=None, cancel=None, images=(), resources=None):
        if resources and resources.tools:
            from agent_http import chat
            return chat(self,prompt,images,resources,cancel,on_event)
        path, body = self.request(prompt,images)
        headers = self.headers()
        headers["Accept"] = "application/x-ndjson" if self.name=="ollama" else "text/event-stream"
        return self.transport(self.base+path, headers, body, self.consume, cancel=cancel, on_event=on_event)

    def consume(self, response, emit):
        parts, usage, done, model, size = [], {}, False, "", 0
        frames = ndjson(response) if self.name=="ollama" else sse(response)
        for frame in frames:
            if frame is None:
                done = True
                break
            if frame.get("error"):
                error = frame["error"]
                status = error.get("code") if isinstance(error,dict) else None
                raise ProviderError(code=classify(status) if type(status) is int else "response")
            try:
                delta, thinking, ended, measured, name = self.frame(frame)
            except (TypeError,AttributeError):
                raise ProviderError(code="response") from None
            if not isinstance(delta,str) or (name and not isinstance(name,str)):
                raise ProviderError(code="response")
            if name:
                model = name
            usage.update(measured)
            if thinking:
                emit({"type":"thinking"})
            if delta:
                size += len(delta)
                if size>28000:
                    raise ProviderError(code="response")
                parts.append(delta)
                emit({"type":"delta","text":delta})
            if ended:
                done = True
                break
        if not done:
            raise ProviderError(code="response")
        return result(self.config,"".join(parts),usage,model)

    def frame(self, frame):
        if self.name in ("openai","deepseek"):
            used = extract_usage(self.name, frame.get("usage"))
            data = first(frame.get("choices"))
            patch = data.get("delta") or {}
            stop = data.get("finish_reason")
            if stop and stop!="stop":
                raise ProviderError(code="response")
            return patch.get("content") or "", bool(patch.get("reasoning_content")), False, used, frame.get("model")
        if self.name=="ollama":
            used = extract_usage("ollama", frame)
            if frame.get("done_reason") not in (None,"stop"):
                raise ProviderError(code="response")
            return frame.get("response") or "", bool(frame.get("thinking")), frame.get("done") is True, used, frame.get("model")
        if self.name=="gemini":
            data = first(frame.get("candidates"))
            parts = (data.get("content") or {}).get("parts") or []
            stop = data.get("finishReason")
            if stop and stop!="STOP":
                raise ProviderError(code="response")
            used = extract_usage("gemini", frame.get("usageMetadata"))
            return ("".join(part.get("text","") for part in parts if not part.get("thought")),
                    any(part.get("thought") for part in parts), stop=="STOP", used, frame.get("modelVersion"))
        tag = frame.get("type")
        head = frame.get("message") or {}
        patch = frame.get("delta") or {}
        if patch.get("stop_reason") not in (None,"end_turn","stop_sequence"):
            raise ProviderError(code="response")
        used = extract_usage("claude", frame.get("usage") or head.get("usage"))
        return (patch.get("text","") if patch.get("type")=="text_delta" else "",
                patch.get("type")=="thinking_delta",tag=="message_stop",used,head.get("model"))

