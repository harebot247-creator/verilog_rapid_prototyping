"""Anthropic Messages API <-> OpenAI chat completions, for pinning Claude Code to a slot.

llama-server's own /v1/messages converts the request to a chat completion
internally but drops every field it does not know, id_slot included, so Claude
Code's requests would land in whatever slot the server picks, evicting another
run's cached conversation. The proxy therefore sends a pinned run's /v1/messages
to /v1/chat/completions itself (with id_slot) and converts the answer back.

Both directions mirror llama-server's own conversion (tools/server/server-chat.cpp
server_chat_convert_anthropic_to_oai and server-task.cpp to_json_anthropic*), so
the rendered prompt, and so the prompt cache, is what the server's /v1/messages
would have produced. One difference: a "system" role inside messages (which
llama-server passes through, and which the Qwen template rejects as "System
message must be at the beginning") is sent as a user message instead.

Standard library only.
"""
from __future__ import annotations

import json
import uuid


def _text_of_system(system) -> str | None:
    if system is None:
        return None
    if isinstance(system, str):
        return system
    if isinstance(system, list):
        return "".join(block.get("text", "") for block in system
                       if isinstance(block, dict) and block.get("type") == "text")
    return None


def _image(source: dict) -> dict | None:
    if source.get("type") == "base64":
        url = f"data:{source.get('media_type', 'image/jpeg')};base64,{source.get('data', '')}"
    elif source.get("type") == "url":
        url = source.get("url", "")
    else:
        return None
    return {"type": "image_url", "image_url": {"url": url}}


def _tool_result(block: dict) -> dict:
    content = block.get("content")
    message = {"role": "tool", "tool_call_id": block.get("tool_use_id", "")}
    if isinstance(content, str):
        message["content"] = content
    elif isinstance(content, list):
        text, parts, images = "", [], False
        for item in content:
            if item.get("type") == "text":
                text += item.get("text", "")
                parts.append({"type": "text", "text": item.get("text", "")})
            elif item.get("type") == "image":
                images = True
                image = _image(item.get("source") or {})
                if image:
                    parts.append(image)
        message["content"] = parts if images else text
    else:
        message["content"] = ""
    return message


def request_to_chat(body: dict, slot: int) -> dict:
    """An Anthropic Messages request -> a non-streaming chat completion request on ``slot``."""
    messages = []
    system = _text_of_system(body.get("system"))
    if system is not None:
        messages.append({"role": "system", "content": system})
    for message in body.get("messages") or []:
        role = message.get("role", "")
        if role == "system":  # mid-conversation: the Qwen template refuses it there
            role = "user"
            message = {**message, "role": role}
        if "content" not in message:
            if role != "assistant":
                messages.append(message)
            continue
        content = message["content"]
        if not isinstance(content, list):
            messages.append(message)
            continue
        calls, parts, results, reasoning = [], [], [], ""
        for block in content:
            kind = block.get("type")
            if kind == "text":
                parts.append(block)
            elif kind == "thinking":
                reasoning += block.get("thinking", "")
            elif kind == "image":
                image = _image(block.get("source") or {})
                if image:
                    parts.append(image)
            elif kind == "tool_use":
                calls.append({"id": block.get("id", ""), "type": "function",
                              "function": {"name": block.get("name", ""),
                                           # as llama-server's nlohmann dump(): compact, keys sorted
                                           "arguments": json.dumps(block.get("input", {}), sort_keys=True,
                                                                   separators=(",", ":"))}})
            elif kind == "tool_result":
                results.append(_tool_result(block))
        if parts or calls or reasoning:
            converted = {"role": role, "content": parts if parts else ""}
            if calls:
                converted["tool_calls"] = calls
            if reasoning:
                converted["reasoning_content"] = reasoning
            messages.append(converted)
        messages.extend(results)
    chat = {"messages": messages, "stream": False, "id_slot": slot,
            "max_tokens": body.get("max_tokens", 4096)}
    if isinstance(body.get("tools"), list):
        chat["tools"] = [{"type": "function", "function": {
            "name": tool.get("name", ""), "description": tool.get("description", ""),
            "parameters": tool.get("input_schema", {})}} for tool in body["tools"]]
    choice = body.get("tool_choice")
    if isinstance(choice, dict):
        if choice.get("type") == "auto":
            chat["tool_choice"] = "auto"
        elif choice.get("type") in ("any", "tool"):
            chat["tool_choice"] = "required"
    if "stop_sequences" in body:
        chat["stop"] = body["stop_sequences"]
    for key in ("temperature", "top_p", "top_k", "chat_template_kwargs"):
        if key in body:
            chat[key] = body[key]
    thinking = body.get("thinking")
    if isinstance(thinking, dict) and thinking.get("type") == "enabled":
        chat["thinking_budget_tokens"] = thinking.get("budget_tokens", 10000)
    return chat


def chat_to_message(reply: dict, model: str | None = None) -> dict:
    """A chat completion answer -> an Anthropic Messages response."""
    choice = (reply.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    blocks = []
    if message.get("reasoning_content"):
        blocks.append({"type": "thinking", "thinking": message["reasoning_content"], "signature": ""})
    if message.get("content"):
        blocks.append({"type": "text", "text": message["content"]})
    calls = message.get("tool_calls") or []
    for call in calls:
        function = call.get("function") or {}
        try:
            arguments = json.loads(function.get("arguments") or "{}")
        except ValueError:
            arguments = {}
        blocks.append({"type": "tool_use", "id": call.get("id") or f"toolu_{uuid.uuid4().hex[:24]}",
                       "name": function.get("name", ""), "input": arguments})
    finish = choice.get("finish_reason")
    stop_reason = "max_tokens" if finish == "length" else ("tool_use" if calls else "end_turn")
    timings, usage = reply.get("timings") or {}, reply.get("usage") or {}
    cached = timings.get("cache_n", 0)
    prompt = usage.get("prompt_tokens", timings.get("prompt_n", 0) + cached)
    return {"id": reply.get("id") or f"msg_{uuid.uuid4().hex[:24]}", "type": "message",
            "role": "assistant", "content": blocks, "model": model or reply.get("model", "local"),
            "stop_reason": stop_reason, "stop_sequence": None,
            "usage": {"cache_read_input_tokens": cached, "input_tokens": max(0, prompt - cached),
                      "output_tokens": usage.get("completion_tokens", timings.get("predicted_n", 0))}}


def stream_events(message: dict) -> list[tuple[str, dict]]:
    """A complete Anthropic message as the event stream a streaming client expects
    (the same events, in the same order, as llama-server's own stream)."""
    events = [("message_start", {"type": "message_start", "message": {
        **{key: message[key] for key in ("id", "type", "role", "model")}, "content": [],
        "stop_reason": None, "stop_sequence": None,
        "usage": {**message["usage"], "output_tokens": 0}}})]
    for index, block in enumerate(message["content"]):
        if block["type"] == "thinking":
            events += [("content_block_start", {"type": "content_block_start", "index": index,
                                                "content_block": {"type": "thinking", "thinking": ""}}),
                       ("content_block_delta", {"type": "content_block_delta", "index": index,
                                                "delta": {"type": "thinking_delta",
                                                          "thinking": block["thinking"]}}),
                       ("content_block_delta", {"type": "content_block_delta", "index": index,
                                                "delta": {"type": "signature_delta", "signature": ""}})]
        elif block["type"] == "text":
            events += [("content_block_start", {"type": "content_block_start", "index": index,
                                                "content_block": {"type": "text", "text": ""}}),
                       ("content_block_delta", {"type": "content_block_delta", "index": index,
                                                "delta": {"type": "text_delta", "text": block["text"]}})]
        else:
            events += [("content_block_start", {"type": "content_block_start", "index": index,
                                                "content_block": {"type": "tool_use", "id": block["id"],
                                                                  "name": block["name"], "input": {}}}),
                       ("content_block_delta", {"type": "content_block_delta", "index": index,
                                                "delta": {"type": "input_json_delta",
                                                          "partial_json": json.dumps(block["input"])}})]
        events.append(("content_block_stop", {"type": "content_block_stop", "index": index}))
    events += [("message_delta", {"type": "message_delta",
                                  "delta": {"stop_reason": message["stop_reason"], "stop_sequence": None},
                                  "usage": {"output_tokens": message["usage"]["output_tokens"]}}),
               ("message_stop", {"type": "message_stop"})]
    return events


def sse(event: str, data: dict) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n".encode()


def error_body(status: int, text: str) -> dict:
    """An upstream error in the Anthropic error format."""
    try:
        message = (json.loads(text).get("error") or {}).get("message") or text
    except (ValueError, AttributeError):
        message = text
    kind = "invalid_request_error" if 400 <= status < 500 else "api_error"
    return {"type": "error", "error": {"type": kind, "message": str(message)[:2000]}}
