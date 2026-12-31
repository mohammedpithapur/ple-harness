# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Tool-calling harness for any OpenAI-compatible model endpoint.

Connects to `MODEL_BASE_URL` using `MODEL_API_KEY` and `MODEL_NAME`. The model
works in the task container through four built-in tools (`bash`, `read_file`,
`write_file`, `edit_file`) plus the task's own MCP tools, and finishes when it
provides a complete answer without calling a tool. That answer becomes the final
message. Calls go to the Chat Completions API, or to the Responses API for
OpenAI's GPT-6 models (`RESPONSES_MODELS`).

Optional environment variables: `MAX_OUTPUT_TOKENS` (default `32000`),
`COMPACT_AT_TOKENS` (default `150000`), and `REASONING_EFFORT` (default `max`
for Claude, GLM, GPT-6 and DeepSeek-V4, `high` for other models).
"""

from __future__ import annotations

import asyncio
from email.utils import parsedate_to_datetime
import json
import os
import posixpath
import random
import re
import shlex
import sys
import time
import types
from typing import Any

import openai

WATCH_NUDGE = int(os.environ.get("PLE_WATCH_NUDGE", "25"))
WATCH_LOCK = int(os.environ.get("PLE_WATCH_LOCK", "50"))
# shell commands that only look at things (a watchdog pause blocks these, never scripts that write)
READISH = re.compile(r"^\s*(cat|head|tail|less|more|grep|rg|egrep|sed\s+-n|awk|ls|find|tree|wc|file|stat|pdftotext|"
                     r"pdfinfo|strings|unzip\s+-l|zipinfo|xxd|od|diff|du|echo)\b")
import taskbridge

MODEL = os.environ.get("MODEL_NAME", "")
# The model's highest reasoning level: max for Claude, GLM, GPT-6 and
# DeepSeek-V4, high for the others (Gemini refuses max). REASONING_EFFORT
# overrides it.
MAX_EFFORT_MODELS = ("claude", "glm", "gpt-6", "deepseek-v4")
EFFORT = os.environ.get("REASONING_EFFORT") or (
    "max" if any(m in MODEL.lower() for m in MAX_EFFORT_MODELS) else "high"
)
# OpenAI's GPT-6 models only support function tools combined with
# reasoning_effort on the Responses API. Other models also switch to
# /v1/responses if /v1/chat/completions returns a 400 directing them there.
RESPONSES_MODELS = ("gpt-6",)
RESPONSES_ONLY = re.compile(
    r"/v1/responses|not supported.{0,80} in /v1/chat/completions"
)
# Claude reuses a cached prompt prefix only where a request marks one
# (marked()); other models cache on their own.
CACHE_MARK = "claude" in MODEL.lower()
COMPACT_AT_TOKENS = int(os.environ.get("COMPACT_AT_TOKENS", "150000"))
TOOL_RESULT_CHARS = 30_000
# MCP tools are offered as functions up to this many characters of JSON in all
DIRECT_MCP_CHARS = 40_000
# functions one request may offer (OpenAI's limit), the built-in four included
MAX_TOOLS = 128
KEEP_RECENT_RESULTS = 12
FINISH_MARGIN_SEC = 180
MAX_CHECKS = int(os.environ.get("MAX_CHECKS", "4"))  # in-context "not finished" nudges
MIN_INTERVAL = float(os.environ.get("MODEL_MIN_INTERVAL_SEC", "0"))  # dev: spread calls on shared free tiers
_last_call = [0.0]


class rate_limited:  # pylint: disable=invalid-name
  n = 0  # 429s seen so far in this process
  until = 0.0  # monotonic time when the endpoint allows another request


def retry_after(exc: openai.APIStatusError) -> float:
  """Retry-After may contain seconds or an HTTP date. Some proxies omit it."""
  headers = getattr(getattr(exc, "response", None), "headers", {})
  value = (headers.get("retry-after") or headers.get("Retry-After") or "").strip()
  if not value:
    return 0.0
  try:
    if re.fullmatch(r"[0-9]+", value):
      return float(value)
    when = parsedate_to_datetime(value)
    if when.tzinfo is not None:
      return max(0.0, when.timestamp() - time.time())
  except (ValueError, TypeError, OverflowError, OSError):
    pass
  return 0.0


async def throttle(session: Any = None, reserve: float = 0) -> None:
  """Space starts across concurrent agents without serializing their streams."""
  while True:
    now = time.monotonic()
    gap = max(_last_call[0] + MIN_INTERVAL, rate_limited.until) - now
    left = session.time_left() if session is not None else None
    if left is not None and left <= reserve + max(0, gap):
      raise OutOfTime("not enough time for model request before reserve")
    if gap <= 0:
      # No await between checking and claiming a slot on this event loop.
      _last_call[0] = now
      return
    # A sibling may wake first or extend the cooldown while we sleep.
    await asyncio.sleep(gap)


RETRY_WAITS = (5, 15, 30, 60, 120, 180, 300)  # free tiers rate-limit for minutes
# How endpoints word an error saying the conversation no longer fits (xAI's:
# "maximum prompt length is N but the request contains M tokens"). OpenAI's
# error for too many tools ("'tools': array too long") does not match.
CONTEXT_FULL = re.compile(
    r"context.?(length|window|size|limit)|maximum context|too many"
    r" tokens|prompt is too long|maximum prompt length"
    r"|(input|prompt|request|messages?)\b[^.]{0,40}(too long|exceed)"
    r"|exceed[^.]{0,40}(token|context)",
    re.I,
)
# The context window and the prompt's share of it, as vLLM, OpenAI, Anthropic,
# Gemini and xAI word them in such an error.
WINDOW_RE = re.compile(
    r"maximum context length (?:is |of )?(\d+)"
    r"|context (?:window|length|size)(?: limit)?(?: is| of)? (\d+)"
    r"|tokens? > (\d+) maximum|maximum number of tokens allowed \((\d+)\)"
    r"|maximum prompt length is (\d+)",
    re.I,
)
PROMPT_RE = re.compile(
    r"(\d+) input tokens|(\d+) in the messages|prompt is too long: (\d+)"
    r"|input token count \((\d+)\)|request contains (\d+) tokens",
    re.I,
)
MIN_OUTPUT = 1024  # the fewest output tokens to ask for
# characters an unread tool result keeps, however full the context
UNREAD_KEEP = 600
# tokens left free in the window, since tokenizers count a little differently
CONTEXT_MARGIN = 1024
# How endpoints word an error refusing a parameter or value outright, unlike one
# that names a smaller maximum.
UNSUPPORTED = re.compile(
    r"unsupported|unrecogni[sz]ed|unknown|not supported|does not support|not"
    r" (allowed|permitted)"
    r"|extra (inputs|fields)|unexpected",
    re.I,
)
# The standard fields of a streamed tool call, of its function, and of a reply's
# delta. Any other field an endpoint sends goes back with the message: Gemini
# refuses a tool call without its thought signature, which comes in the call's
# extra_content.
CALL_FIELDS = {"index", "id", "type", "function"}
FUNCTION_FIELDS = {"name", "arguments"}
DELTA_FIELDS = {
    "role",
    "content",
    "tool_calls",
    "function_call",
    "refusal",
    "audio",
    "annotations",
    "reasoning_content",
    "reasoning",
}

class KeyPool:
  """One client per API key; each call takes the next key in turn.

  MODEL_API_KEY may hold several comma-separated keys (dev runs on free tiers
  whose rate limit is per key). Each process starts at a different key so that
  parallel tasks spread their load. With one key this is a plain client.
  """

  def __init__(self, keys: list[str]):
    self.clients = [
        openai.AsyncOpenAI(base_url=os.environ.get("MODEL_BASE_URL"), api_key=k,
                           max_retries=0, timeout=900)
        for k in keys
    ]
    self.i = (os.getpid() + int(time.time())) % len(self.clients)

  def __len__(self) -> int:
    return len(self.clients)

  def __getattr__(self, name: str) -> Any:
    c = self.clients[self.i]
    self.i = (self.i + 1) % len(self.clients)
    return getattr(c, name)


client = KeyPool(
    [k.strip() for k in (os.environ.get("MODEL_API_KEY") or "none").split(",") if k.strip()] or ["none"]
)

SYSTEM = """You are an expert engineer working on a task in a Linux container. Your tools act inside it: bash (it \
starts in {workdir}), read_file, write_file and edit_file. The container has no internet access.{mcp}

How to work:
- Read the whole task, then look at the files you were given before choosing an approach.
- Work in small, verified steps. Compute numbers with code rather than by hand, and check units.
- When the task says how the result is checked (a time limit, a format, a test), check it that way yourself.
- Write each deliverable exactly where, under the name and in the format the task asks for. Write it early, then \
improve it.
- Produce office and binary formats (docx, xlsx, pdf, ...) with code, such as python3 and the libraries in the \
container, so they are real files of that format.
- Before you finish, open every deliverable again and check that it is complete and readable.
- You have about {minutes} minutes in total; the time left is shown after the results of your tools.

When the work is done, answer without calling a tool: a short summary of what you delivered (the path of each file) \
and the key results. That answer is graded together with your files."""

MCP_DIRECT = """

The task also offers its own tools (the functions named <server>__<tool>)."""

MCP_CATALOG = """

The task also offers its own tools, listed below by server. Call mcp_find to see a tool's parameters, then mcp_call \
to run it.
{catalog}"""

SUMMARY_PROMPT = """The conversation is getting long, so the earlier turns will be removed. Write notes that let you \
continue without them: what the task requires, what you found in the files, every file you created or changed (with \
its path and state), the numbers and decisions so far, and what remains to do. Be specific."""


def tool(
    name: str, description: str, required: list[str], **properties: Any
) -> dict[str, Any]:
  """Builds an OpenAI function-tool definition dictionary.

  Args:
    name: Tool function name.
    description: Human-readable tool description.
    required: List of required parameter names.
    **properties: Parameter JSON Schema definitions keyed by parameter name.

  Returns:
    An OpenAI function-tool specification dictionary.
  """
  return {
      "type": "function",
      "function": {
          "name": name,
          "description": description,
          "parameters": {
              "type": "object",
              "properties": properties,
              "required": required,
          },
      },
  }


TOOLS = [
    tool(
        "bash",
        "Run a bash command in the task container and return its exit code and"
        " output. Each call starts a new shell in the working directory: only"
        " files persist between calls.",
        ["command"],
        command={"type": "string"},
        timeout_sec={
            "type": "integer",
            "description": (
                "Stop the command after this many seconds (default 120)."
            ),
        },
    ),
    tool(
        "view_image",
        "Look at a drawing or image (PNG, JPG, or one page of a PDF) as a picture."
        " Use it for layouts, plans, sections and callouts that text extraction"
        " cannot show; ask for a region (box) to read small text. At most 2 per turn.",
        ["path"],
        path={"type": "string"},
        box={"type": "array", "items": {"type": "integer"},
             "description": "optional region x0, y0, x1, y1 in source pixels"},
        page={"type": "integer", "description": "PDF page number (default 1)"},
        max_side={"type": "integer", "description": "longest side in pixels, 400-2000 (default 1400)"},
    ),
    tool(
        "read_file",
        "Read a text file from the task container.",
        ["path"],
        path={"type": "string"},
    ),
    tool(
        "write_workbook",
        "Create an .xlsx workbook, or replace whole sheets of an existing one"
        " (sheets not named are kept): sheets maps each sheet name to its rows"
        " (lists of cells, the first row being the header). A text cell starting"
        " with '=' is written as a live formula.",
        ["path", "sheets"],
        path={"type": "string"},
        sheets={"type": "object", "additionalProperties": {
            "type": "array", "items": {"type": "array", "items": {}}}},
    ),
    tool(
        "write_file",
        "Create or overwrite a file in the task container; parent directories"
        " are created.",
        ["path", "content"],
        path={"type": "string"},
        content={"type": "string"},
        append={
            "type": "boolean",
            "description": (
                "Add to the end of the file instead (write a large file in"
                " parts)."
            ),
        },
    ),
    tool(
        "apply_patch",
        "Apply a patch in the '*** Begin Patch' format: '*** Add File: <path>'"
        " (lines starting with +), '*** Update File: <path>' (hunks after '@@'"
        " with ' ' context, '-' removed and '+' added lines) or '*** Delete"
        " File: <path>', ending with '*** End Patch'.",
        ["input"],
        input={"type": "string"},
    ),
    tool(
        "edit_file",
        "Replace exact text in a file. old_text must occur exactly once unless"
        " replace_all is true.",
        ["path", "old_text", "new_text"],
        path={"type": "string"},
        old_text={"type": "string"},
        new_text={"type": "string"},
        replace_all={"type": "boolean"},
    ),
]
if os.environ.get("PLE_APPLY_PATCH", "1") == "0":
  TOOLS = [t for t in TOOLS if t["function"]["name"] != "apply_patch"]
if os.environ.get("PLE_VISION", "0") == "0":
  # off until A/B-tested; a model without image input would get HTTP 400s
  TOOLS = [t for t in TOOLS if t["function"]["name"] != "view_image"]
MCP_TOOLS = [
    tool(
        "mcp_find",
        "Show the description and parameters of the task's own tools that match"
        " a query.",
        ["query"],
        query={
            "type": "string",
            "description": "A tool name, or words describing what you need.",
        },
    ),
    tool(
        "mcp_call",
        "Run one of the task's own tools.",
        ["tool", "arguments"],
        tool={"type": "string", "description": "The tool's name as listed."},
        arguments={"type": "object"},
    ),
]


def clip(text: str, limit: int = TOOL_RESULT_CHARS) -> str:
  """Truncates `text` in the middle if it exceeds `limit` characters.

  Args:
    text: String to clip.
    limit: Maximum character length before truncation.

  Returns:
    The original string if within `limit`, or a middle-truncated string.
  """
  if len(text) <= limit:
    return text
  head = limit * 2 // 3
  return (
      f"{text[:head]}\n[... {len(text) - limit} characters cut"
      f" ...]\n{text[-(limit - head):]}"
  )


def parse_arguments(call: dict[str, Any]) -> dict[str, Any] | str:
  """Parses a tool call's arguments into a dict or returns an error string.

  Rewrites `call["arguments"]` as canonical JSON (`"{}"` when invalid) because
  endpoints reject conversations containing malformed tool-call arguments.

  Args:
    call: Tool-call dictionary with an `arguments` JSON string field.

  Returns:
    The parsed arguments dictionary, or an error string for the model.
  """

  def reject(constant):
    raise ValueError(f"{constant} is not valid JSON")

  try:
    args = json.loads(call["arguments"] or "{}", parse_constant=reject)
    if not isinstance(args, dict):
      raise ValueError("the arguments must be a JSON object")
    call["arguments"] = (
        json.dumps(args, ensure_ascii=False)
        .encode("utf-8", "replace")
        .decode("utf-8")
    )
    return args
  except ValueError as exc:
    call["arguments"] = "{}"
    return (
        f"error: the arguments are not a valid JSON object ({exc}); send the"
        " call again"
    )


def unique_name(name: str, taken: Any) -> str:
  """Truncates `name` to 64 chars and appends `_2`, `_3`, ... if in `taken`.

  Args:
    name: Desired function name.
    taken: Collection or mapping of already-used function names.

  Returns:
    A unique function name of at most 64 characters.
  """
  candidate, n = name[:64], 1
  while candidate in taken:
    n += 1
    candidate = f"{name[:63 - len(str(n))]}_{n}"
  return candidate


def visible(text: str) -> str:
  """Strips `<think>...</think>` reasoning blocks from `text`.

  Args:
    text: Assistant response content string.

  Returns:
    The trimmed response text with inline `<think>` blocks removed.
  """
  return re.sub(r"<think>.*?(</think>|$)", "", text or "", flags=re.S).strip()


def extra_fields(part: Any, known: set[str]) -> dict[str, Any]:
  """Extracts non-null extra fields from a streamed SDK object `part`.

  The OpenAI SDK stores undeclared provider fields in `part.model_extra`.

  Args:
    part: Streamed Pydantic model object (delta, tool call, or function).
    known: Set of standard field names to exclude.

  Returns:
    Dictionary of extra fields not in `known` whose values are not `None`.
  """
  fields = getattr(part, "model_extra", None) or {}
  return {k: v for k, v in fields.items() if k not in known and v is not None}


def merged(old: Any, new: Any, key: str = "") -> Any:
  """Merges a single delta's extra field value `new` into `old`.

  Merges dictionaries key-by-key, concatenates lists, and replaces scalars.
  Delegates `thinking_blocks` lists to `thinking_blocks()`.

  Args:
    old: Accumulated field value so far.
    new: Incoming delta field value.
    key: Field name being merged.

  Returns:
    The merged field value.
  """
  if key == "thinking_blocks" and isinstance(new, list):
    return thinking_blocks(old if isinstance(old, list) else [], new)
  if isinstance(old, dict) and isinstance(new, dict):
    return {**old, **{k: merged(old.get(k), v, k) for k, v in new.items()}}
  if isinstance(old, list) and isinstance(new, list):
    return old + new
  return new


def thinking_blocks(
    blocks: list[dict[str, Any]], new: list[Any]
) -> list[dict[str, Any]]:
  """Accumulates streamed Claude `thinking_blocks` deltas.

  Joins consecutive deltas into the current block until a `signature` closes it;
  redacted blocks (containing `data`) arrive whole and are kept separate.

  Args:
    blocks: Existing list of accumulated thinking blocks.
    new: New list of thinking block deltas from the stream chunk.

  Returns:
    Updated list of thinking block dictionaries.
  """
  out = [dict(b) for b in blocks]
  for b in new:
    if not isinstance(b, dict):
      continue
    last = out[-1] if out else None
    if (
        last is None
        or last.get("signature")
        or last.get("data")
        or b.get("data")
        or last.get("type") != b.get("type")
    ):
      out.append(dict(b))
      continue
    last["thinking"] = (last.get("thinking") or "") + (b.get("thinking") or "")
    if b.get("signature"):
      last["signature"] = b["signature"]
  return out


def signed(block: Any) -> bool:
  """Returns whether `block` has a `signature` or redacted `data` field.

  Args:
    block: Candidate thinking block dictionary.

  Returns:
    `True` if Claude will accept `block` in a subsequent turn, else `False`.
  """
  return isinstance(block, dict) and bool(
      block.get("signature") or block.get("data")
  )


def drop_thinking(
    message: dict[str, Any], unless: Any = lambda block: False
) -> dict[str, Any]:
  """Filters `thinking_blocks` in `message`, keeping blocks matching `unless`.

  Args:
    message: Assistant message dictionary to modify in place.
    unless: Predicate `unless(block)` returning `True` for blocks to keep.

  Returns:
    The modified `message` dictionary.
  """
  if isinstance(message.get("thinking_blocks"), list):
    message["thinking_blocks"] = [
        b for b in message["thinking_blocks"] if unless(b)
    ]
  fields = message.get("provider_specific_fields")
  if isinstance(fields, dict) and isinstance(
      fields.get("thinking_blocks"), list
  ):
    message["provider_specific_fields"] = {
        **fields,
        "thinking_blocks": [b for b in fields["thinking_blocks"] if unless(b)],
    }
  return message


def marked(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
  """Returns the messages a Chat Completions call sends.

  For Claude, this is a copy whose system prompt and newest message carry
  `cache_control` (2 of Claude's 4 cache breakpoints), so every turn reads the
  conversation so far from the cache instead of paying for all of it again.
  The stored conversation stays as it is.

  Args:
    messages: The conversation so far.

  Returns:
    `messages` itself for other models, or the marked copy for Claude.
  """
  if not CACHE_MARK:
    return messages
  out = list(messages)
  for i in {0, len(out) - 1}:
    m, content = out[i], out[i].get("content")
    if isinstance(content, str) and content:
      out[i] = {
          **m,
          "content": [{
              "type": "text",
              "text": content,
              "cache_control": {"type": "ephemeral"},
          }],
      }
    else:
      out[i] = {**m, "cache_control": {"type": "ephemeral"}}
  return out


def response_input(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
  """Converts Chat Completions messages into Responses API input items.

  Assistant turns produced by the Responses API are replayed using their saved
  output items (including encrypted reasoning). Each function call takes its id
  and name from the turn's stored tool call, and its arguments as
  `parse_arguments` rewrote them.

  Args:
    messages: Conversation messages in Chat Completions format.

  Returns:
    The `input` list for a Responses API call.
  """
  items = []
  for m in messages:
    if m["role"] == "tool":
      items.append({
          "type": "function_call_output",
          "call_id": m["tool_call_id"],
          "output": m["content"],
      })
    elif m["role"] != "assistant":
      items.append({"role": m["role"], "content": m["content"]})
    elif "output_items" in m:
      calls = iter(m.get("tool_calls") or [])
      for item in m["output_items"]:
        call = None
        if item.get("type") == "function_call":
          call = next(calls, None)
        if call:
          item = {
              **item,
              "call_id": call["id"],
              "name": call["function"]["name"],
              "arguments": call["function"]["arguments"],
          }
        items.append(item)
    else:
      if m.get("content"):
        items.append({"role": "assistant", "content": m["content"]})
      items += [
          {
              "type": "function_call",
              "call_id": c["id"],
              "name": c["function"]["name"],
              "arguments": c["function"]["arguments"],
          }
          for c in m.get("tool_calls") or []
      ]
  return items


def chat_usage(usage: Any) -> Any:
  """Returns Responses API `usage` in the shape `record` and `report` read.

  Args:
    usage: A Responses API usage object, or None.

  Returns:
    An object with `prompt_tokens`, `completion_tokens` and
    `prompt_tokens_details.cached_tokens`, as Chat Completions reports them, or
    None.
  """
  if usage is None:
    return None
  details = getattr(usage, "input_tokens_details", None)
  return types.SimpleNamespace(
      prompt_tokens=usage.input_tokens or 0,
      completion_tokens=usage.output_tokens or 0,
      prompt_tokens_details=types.SimpleNamespace(
          cached_tokens=getattr(details, "cached_tokens", 0) or 0
      ),
  )


class MCPServer(taskbridge.MCPClient):
  """Client wrapper for a single task MCP server and its discovered tools."""

  def __init__(self, session: taskbridge.Session, spec: dict[str, Any]):
    super().__init__(session, spec["url"], client="custom-harness")
    self.name = spec["name"]
    self.tools: list[dict[str, Any]] = []

  async def start(self) -> None:
    """Initializes the MCP session and fetches the server's tool list."""
    await self.initialize()
    self.tools = await self.list_tools()

  async def call(self, name: str, arguments: dict[str, Any]) -> str:
    """Calls tool `name` on the MCP server and formats the result as text.

    Args:
      name: Unprefixed MCP tool name on this server.
      arguments: Tool input arguments dictionary.

    Returns:
      Formatted text output (prefixed with `error: ` if `isError` is set).
    """
    result = await self.call_tool(name, arguments)
    parts = []
    content = (
        result.get("content") if isinstance(result.get("content"), list) else []
    )
    for item in content:
      kind = item.get("type") if isinstance(item, dict) else None
      if kind == "text":
        parts.append(str(item.get("text", "")))
      elif kind == "resource":
        parts.append(json.dumps(item.get("resource"))[:TOOL_RESULT_CHARS])
      elif kind == "resource_link":  # its uri, name and mimeType
        parts.append(json.dumps(item)[:TOOL_RESULT_CHARS])
      else:
        parts.append(f"[{kind or 'unknown'} content not shown]")
    if not parts and result.get("structuredContent") is not None:
      parts.append(json.dumps(result["structuredContent"]))
    text = "\n".join(parts) or "(no content)"
    return f"error: {text}" if result.get("isError") else text


class Reply:
  """Accumulates a streamed chat-completion response and its tool calls."""

  def __init__(self):
    self.text, self.reasoning, self.calls, self.usage, self.finish = (
        "",
        "",
        {},
        None,
        None,
    )
    self.extra = {}  # fields beyond DELTA_FIELDS, sent back with the message
    self._by_index, self._by_id, self._last = {}, {}, None

  def add_call(self, part: Any) -> None:
    """Adds one streamed tool-call delta to the accumulated calls.

    Groups deltas by `index`, or by `id` when an endpoint omits or reuses
    `index`. Deltas with neither continue the most recent call unless
    `_another_call` detects a new call boundary. Preserves provider-specific
    extra fields on both the call and its `function`.

    Args:
      part: Streamed tool-call delta object from a completion chunk.
    """
    index, call_id = (
        getattr(part, "index", None),
        getattr(part, "id", None) or "",
    )
    function = getattr(part, "function", None)
    name = (getattr(function, "name", None) or "") if function else ""
    key = self._by_index.get(index) if index is not None else None
    if (
        key is not None
        and call_id
        and self.calls[key]["id"] not in ("", call_id)
    ):
      key = None
    if (
        key is not None
        and not call_id
        and name
        and self._another_call(self.calls[key], name)
    ):
      key = None
    if key is None and call_id:
      key = self._by_id.get(call_id)
    if (
        key is None
        and index is None
        and not call_id
        and self._last is not None
        and not (name and self._another_call(self.calls[self._last], name))
    ):
      key = self._last
    if key is None:
      key = len(self.calls)
      self.calls[key] = {
          "id": "",
          "name": "",
          "arguments": "",
          "extra": {},
          "function_extra": {},
      }
    if index is not None:
      self._by_index[index] = key
    if call_id:
      self._by_id[call_id] = key
    call = self.calls[key]
    call["id"] = call["id"] or call_id
    call["name"] = call["name"] or name
    call["arguments"] += (
        (getattr(function, "arguments", None) or "") if function else ""
    )
    call["extra"] = merged(call["extra"], extra_fields(part, CALL_FIELDS))
    if function:
      call["function_extra"] = merged(
          call["function_extra"], extra_fields(function, FUNCTION_FIELDS)
      )
    self._last = key

  @staticmethod
  def _another_call(call: dict[str, Any], name: str) -> bool:
    """Checks whether a nameless-ID delta for `name` starts a new tool call.

    Returns `True` when `call` already has a function name and either `name`
    differs or `call["arguments"]` is already a complete JSON object.

    Args:
      call: Currently accumulating tool-call dictionary.
      name: Function name on the incoming delta.

    Returns:
      `True` if the delta begins a separate tool call, else `False`.
    """
    if not call["name"]:
      return False
    if name != call["name"]:
      return True
    try:
      return isinstance(json.loads(call["arguments"]), dict)
    except ValueError:
      return False

  def message(self) -> dict[str, Any]:
    """Builds the assistant message dict for the conversation history.

    Preserves provider-specific fields while stripping unsigned thinking blocks
    that Claude would reject.

    Returns:
      The formatted assistant message dictionary.
    """
    message = {**self.extra, "role": "assistant", "content": self.text or None}
    if self.calls:
      message["tool_calls"] = [
          {
              **c["extra"],
              "id": c["id"],
              "type": "function",
              "function": {
                  **c["function_extra"],
                  "name": c["name"],
                  "arguments": c["arguments"],
              },
          }
          for c in self.calls.values()
      ]
    if self.reasoning:
      message["reasoning_content"] = self.reasoning
    return drop_thinking(message, unless=signed)


class OutOfTime(Exception):  # pylint: disable=g-bad-exception-name
  """Raised when retrying a failed model call would exceed the time budget."""


class CutOff(asyncio.TimeoutError):  # pylint: disable=g-bad-exception-name
  """Raised when a streamed reply is cut off by its per-call deadline."""


class StreamBadRequest(openai.OpenAIError):  # pylint: disable=g-bad-exception-name
  """Raised when an SSE stream reports a non-retryable bad request error.

  OpenAI streams report errors via `type` and `code` strings (such as
  `invalid_request_error` or `context_length_exceeded`) instead of an HTTP 400
  status. Treating them as 400-equivalent allows `remedy()` to adjust the
  request rather than retrying it unchanged.
  """


# `type` or `code` values of an in-stream error that mark a bad request
BAD_REQUEST = frozenset({
    "invalid_request_error",
    "context_length_exceeded",
    "invalid_value",
    "invalid_prompt",
})


def stream_error(error: Any) -> openai.OpenAIError:
  """Classifies an in-stream error object as a bad request or a truncated stream.

  Args:
    error: Error object or dict reported inside an SSE stream.

  Returns:
    `StreamBadRequest` if the error type, code, or message indicates an invalid
    request or context overflow; otherwise `StreamCut` so the call is retried.
  """
  def field(name: str) -> Any:
    if isinstance(error, dict):
      return error.get(name)
    return getattr(error, name, None)

  message = str(field("message") or "")
  named = {field("type"), field("code")} & BAD_REQUEST
  if named or CONTEXT_FULL.search(message):
    return StreamBadRequest(message)
  return StreamCut(f"the stream reported an error: {message}")


class StreamCut(openai.OpenAIError):  # pylint: disable=g-bad-exception-name
  """Raised when an SSE stream ends before reporting a finish reason.

  Indicates a dropped connection, proxy timeout, or transient in-stream error.
  The partial response is discarded and the call is retried.
  """



# Checks a deliverable right after it is written (SWE-agent's lesson: a guardrail at
# edit time beats finding the defect hours later). argv: path, spec JSON.
WRITE_CHECK = r"""
import csv, json, os, sys
path, spec = sys.argv[1], json.loads(sys.argv[2] or "{}")
ext = os.path.splitext(path)[1].lower()
norm = lambda v: "".join(ch for ch in str(v).lower() if ch.isalnum())
out = []
try:
    if ext in (".xlsx", ".xlsm"):
        import openpyxl
        wb = openpyxl.load_workbook(path)
        want = spec.get("sheets") or {}
        have = {norm(n): n for n in wb.sheetnames}
        for sheet, cols in want.items():
            name = have.get(norm(sheet))
            if not name:
                out.append(f"missing sheet '{sheet}' (has {wb.sheetnames})")
                continue
            rows = [r for r in wb[name].iter_rows(values_only=True) if any(c not in (None, "") for c in r)]
            head = {norm(c) for c in (rows[0] if rows else []) if c is not None}
            miss = [c for c in cols if norm(c) not in head]
            if miss:
                out.append(f"sheet '{sheet}' lacks columns {miss}")
            if len(rows) < 2:
                out.append(f"sheet '{sheet}' has no data rows")
        # recompute formulas the way graders do (pycel) and report error results
        formulas = [(ws.title, c.coordinate) for ws in wb.worksheets for row in ws.iter_rows()
                    for c in row if isinstance(c.value, str) and c.value.startswith("=")]
        if formulas:
            try:
                from pycel import ExcelCompiler
                xl = ExcelCompiler(filename=path)
                bad = []
                for sheet, ref in formulas[:400]:
                    try:
                        v = xl.evaluate(f"{sheet}!{ref}")
                    except Exception as exc:
                        v = f"#{type(exc).__name__}"
                    if isinstance(v, str) and v.startswith("#"):
                        bad.append(f"{sheet}!{ref}={v}")
                if bad:
                    out.append(f"{len(bad)} formula(s) recompute to an error (graders recompute with pycel): {bad[:6]}")
            except ImportError:
                pass
    elif ext == ".csv":
        with open(path, newline="", encoding="utf-8", errors="replace") as fh:
            rows = [r for r in csv.reader(fh) if any(c.strip() for c in r)]
        cols = spec.get("columns") or []
        head = {norm(c) for c in (rows[0] if rows else [])}
        miss = [c for c in cols if norm(c) not in head]
        if miss:
            out.append(f"lacks columns {miss}")
        if len(rows) < 2:
            out.append("no data rows")
    elif ext == ".json":
        json.load(open(path))
    elif ext == ".py":
        import py_compile
        py_compile.compile(path, doraise=True)
    elif ext == ".md":
        words = len(open(path, encoding="utf-8", errors="replace").read().split())
        if spec.get("min_words") and words < spec["min_words"]:
            out.append(f"{words} words, the task asks for at least {spec['min_words']}")
    elif ext == ".ifc":
        import ifcopenshell
        ifcopenshell.open(path)
except Exception as exc:
    out.append(f"cannot be read back: {type(exc).__name__}: {str(exc)[:200]}")
# placeholder text: graders count such a cell as missing
import re as _re
# s29a division-26: 63 unfilled "[_____]" blanks failed a hard family; fill-in blanks and "[...]" count too
PH = _re.compile(r"^\s*(tbd|tbc|todo|n/?a|xxx+|\?+|placeholder|lorem ipsum.*|to be (determined|confirmed|completed))\s*$|\[(insert|tbd|todo)[^\]]*\]|\b(TBD|TODO|TBC)\b|\[\s*_{3,}\s*\]|\[\s*\.{3,}\s*\]|_{5,}", _re.I)
cells = []
try:
    if ext in (".xlsx", ".xlsm"):
        import openpyxl
        for ws in openpyxl.load_workbook(path).worksheets:
            for row in ws.iter_rows():
                cells += [f"{ws.title}!{c.coordinate}" for c in row if isinstance(c.value, str) and PH.search(c.value)]
    elif ext == ".docx":
        import docx
        for n, para in enumerate(docx.Document(path).paragraphs, 1):
            if PH.search(para.text or ""):
                cells.append(f"paragraph {n}")
    elif ext in (".csv", ".md", ".json", ".txt"):
        for n, line in enumerate(open(path, encoding="utf-8", errors="replace"), 1):
            if ext == ".csv":
                cells += [f"line {n}" for c in line.split(",") if PH.search(c)]
            elif PH.search(line):
                cells.append(f"line {n}")
except Exception:
    pass
if cells:
    out.append(f"{len(cells)} placeholder cell(s)/line(s), counted as missing by graders: {cells[:8]}")
print("CHECK " + ("OK" if not out else "; ".join(out)))
"""


def tool_alias(name: str, args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
  """Maps gpt-oss's trained built-in tool names onto this harness's tools."""
  base = name.split(".")[-1] if name.startswith(("functions.", "container.")) else name
  if name in ("python", "functions.python", "code_interpreter"):
    code = args.get("code") or args.get("input") or args.get("script") or ""
    if isinstance(args, dict) and not code and len(args) == 1:
      code = str(next(iter(args.values())))
    return "bash", {"command": "python3 - <<'PLE_PY'\n" + str(code) + "\nPLE_PY"}
  if name in ("container.exec", "exec", "shell", "run", "terminal"):
    cmd = args.get("cmd") or args.get("command") or ""
    if isinstance(cmd, list):
      cmd = " ".join(shlex.quote(str(c)) for c in cmd)
    return "bash", {"command": str(cmd), **({"timeout_sec": args["timeout"] // 1000}
                                            if isinstance(args.get("timeout"), int) and args["timeout"] > 1000 else {})}
  if base in ("bash", "read_file", "write_file", "write_workbook", "edit_file", "apply_patch"):
    return base, args
  return name, args


def parse_patch(text: str) -> list[dict[str, Any]]:
  """Parses the '*** Begin Patch' format into add / update / delete operations."""
  lines = text.replace("\r\n", "\n").split("\n")
  if not any(l.strip() == "*** Begin Patch" for l in lines):
    raise ValueError("a patch starts with '*** Begin Patch'")
  ops: list[dict[str, Any]] = []
  cur: dict[str, Any] | None = None
  hunk: list[str] | None = None
  for line in lines:
    s = line.rstrip("\n")
    if s.strip() in ("*** Begin Patch", "*** End Patch", "*** End of File"):
      continue
    head = re.match(r"\*\*\* (Add|Update|Delete) File:\s*(.+)$", s)
    if head:
      cur = {"kind": head.group(1).lower(), "path": head.group(2).strip(), "content": "", "hunks": []}
      ops.append(cur)
      hunk = None
      continue
    move = re.match(r"\*\*\* Move to:\s*(.+)$", s)
    if move and cur:
      cur["move"] = move.group(1).strip()
      continue
    if cur is None:
      continue
    if cur["kind"] == "add":
      cur["content"] += (s[1:] if s.startswith("+") else s) + "\n"
    elif cur["kind"] == "update":
      if s.startswith("@@"):
        hunk = []
        cur["hunks"].append(hunk)
        continue
      if hunk is None:
        hunk = []
        cur["hunks"].append(hunk)
      if s[:1] in (" ", "-", "+"):
        hunk.append(s)
      elif s == "":
        hunk.append(" ")
  if not ops:
    raise ValueError("no '*** Add/Update/Delete File:' line in the patch")
  return ops


def apply_hunks(body: str, hunks: list[list[str]]) -> str:
  """Applies update hunks in order, matching context exactly, then ignoring
  trailing whitespace."""
  pos = 0
  for h in hunks:
    while h and h[-1] == " ":
      h = h[:-1]
    if not h:
      continue
    old = "\n".join(l[1:] for l in h if l[0] in " -")
    new = "\n".join(l[1:] for l in h if l[0] in " +")
    at = body.find(old, pos) if old else len(body)
    if at < 0 and old:
      lines = body.split("\n")
      want = [l.rstrip() for l in old.split("\n")]
      for i in range(len(lines) - len(want) + 1):
        if [l.rstrip() for l in lines[i:i + len(want)]] == want:
          at = len("\n".join(lines[:i])) + (1 if i else 0)
          old = "\n".join(lines[i:i + len(want)])
          break
    if at < 0:
      raise ValueError("a hunk's context was not found: " + old[:120])
    # rebuild from the file's own context lines (the patch may differ in spacing)
    orig = iter(old.split("\n"))
    out = []
    for l in h:
      if l[0] == " ":
        out.append(next(orig, l[1:]))
      elif l[0] == "-":
        next(orig, None)
      else:
        out.append(l[1:])
    new = "\n".join(out)
    body = body[:at] + new + body[at + len(old):]
    pos = at + len(new)
  return body


INJECT_EVERY = 120.0  # seconds between inject() polls
STALL_KEEP_CHARS = 8000  # reasoning kept after an output-limit stall
STALL_MAX = 6  # output-limit stalls recovered before they count as ordinary empty turns
EFFORT_STEPS = ("max", "high", "medium", "low")

class Agent:
  """Manages the conversation, tool execution, and context compaction loop."""

  def __init__(
      self,
      session: taskbridge.Session,
      system: str | None = None,
      user: str | None = None,
      read_only: bool = False,
      only_tools: tuple[str, ...] | None = None,
      check: Any = None,
      trace: str | None = None,
      milestone: float | None = None,
  ):
    self.session = session
    # monotonic time by which check() should pass (a first complete version);
    # if it does not, one time-check note is added to the next tool result
    self.milestone = milestone
    # "path|label": a running transcript of this agent's turns in the container
    self.trace = trace
    # check(answer) -> None when the step is done, else what is still missing;
    # an answer that ends the turn early is sent back, in the same context
    self.check = check
    self.checks = 0
    # a phase of the pipeline gives its own prompts; None keeps the defaults
    self.system_template = system or SYSTEM
    self.user_content = user
    self.read_only = read_only
    self.expect: dict[str, dict[str, Any]] = {}  # deliverable basename -> spec (sheets/columns/...)
    # soft watchdog (PLE_WATCHDOG): deliverable paths watched in a writing step; a nudge
    # after WATCH_NUDGE tool calls with no deliverable change, reading paused after
    # WATCH_LOCK, resumed as soon as a deliverable changes (frame, full1: 43 reads, no write)
    self.watch: list[str] = []
    # mistake-proofing (PLE_POKAYOKE): the write tools may create files in an output
    # folder only at the exact deliverable / archive-member paths
    self.outputs: set[str] = set()
    # view_image (PLE_VISION): images to show the model after this turn's tool results
    self.images: list[tuple[str, str]] = []
    self.idle = 0
    self.snap: str | None = None
    # inject() -> None (not ready yet, ask again later), "" (nothing to add, stop asking) or text to add to the
    # next tool result once; polled at most every INJECT_EVERY seconds (requirements from the background scan)
    self.inject: Any = None
    self.inject_at = 0.0
    self.locked = False
    self.watch_fired = 0
    self.tools = [
        t for t in TOOLS
        if (not read_only or t["function"]["name"] in ("bash", "read_file", "view_image"))
        and (only_tools is None or t["function"]["name"] in only_tools)
    ]
    self.only_tools = only_tools
    self.domain_tools = {}
    self.batch_tools = {}
    self.crosscheck = None
    if only_tools is None and not read_only:
      import specialists
      for domain in getattr(session, "specialists", ()):
        self.domain_tools["check_" + domain] = domain
        self.tools.append(specialists.definition(tool, domain))
        if domain in specialists.BATCH:
          self.batch_tools[specialists.BATCH[domain]] = domain
          self.tools.append(specialists.batch_tool(tool, domain))
      if self.domain_tools:
        self.crosscheck = specialists.Review(self.domain_tools.values())
        self.tools.append(tool("skip_crosscheck", "Record why this formula cannot be applied. "
            "Do not substitute guesses for missing evidence.", ["domain","reason"],
            domain={"type":"string","enum":list(self.domain_tools.values())},
            reason={"type":"string","enum":["missing_inputs","outside_scope","incompatible_basis"]}))
    self.memory = getattr(session, "engineering_memory", None) if only_tools is None else None
    if self.memory is not None:
      import engineering_memory
      self.tools.extend(engineering_memory.definitions(tool, read_only))
      if not read_only:
        self.system_template += engineering_memory.GUIDE
        if hasattr(self.memory, "compute"):
          import semantic_memory
          self.tools.append(semantic_memory.definition(tool))
          self.system_template += semantic_memory.GUIDE
    self.engineering_jobs = bool(getattr(session,"engineering_jobs",False)) and only_tools is None and not read_only
    if self.engineering_jobs:
      self.tools.append(tool("run_engineering_model",
          "Execute a bounded structural frame, hydraulic network laminar rectangular duct CFD model or LES mesh assessment, optionally with a scenario sweep. Supply source-derived JSON job; save it to engineering_jobs.json for mandatory export replay. A calculation alone is not export verification.",
          ["job"],job={"type":"string","maxLength":131072}))
      if self.memory is not None and hasattr(self.memory,"candidates"):
        import requirement_checks
        self.tools.append(requirement_checks.definitions(tool))
    self.mcp: dict[str, tuple[MCPServer, dict[str, Any]]] = {}
    self.messages: list[dict[str, Any]] = []
    self.prompt_tokens = 0
    # Each call asks for output_limit(): output_ceiling (MAX_OUTPUT_TOKENS,
    # lowered by shrink_output when the endpoint refuses that many), or less
    # when the context window has less room beside the prompt.
    self.output_ceiling = int(os.environ.get("MAX_OUTPUT_TOKENS", "32000"))
    self.context_window: int | None = None  # learned from a context-full error
    self.max_output = self.output_ceiling  # the limit the last call asked for
    # max_tokens once an endpoint refuses this one
    self.token_limit = "max_completion_tokens"
    # empty once an endpoint refuses it
    self.effort = {"reasoning_effort": EFFORT}
    self.effort_saved: str | None = None  # the level before a stall lowered it
    self.stalls = 0
    # whether calls go to the Responses API rather than Chat Completions
    self.responses = MODEL.lower().startswith(RESPONSES_MODELS)
    self.finish_margin = FINISH_MARGIN_SEC

  async def run(self) -> str:
    """Runs the agent tool-calling loop until the task is complete.

    Returns:
      The final summary message produced by the agent.
    """
    mcp = await self.connect_mcp()
    left = self.session.time_left()
    # time kept for the final summary: FINISH_MARGIN_SEC, or a quarter of a
    # short task's time
    self.finish_margin = (
        FINISH_MARGIN_SEC
        if left is None
        else min(FINISH_MARGIN_SEC, max(left, 0) / 4)
    )
    self.messages = [
        {
            "role": "system",
            "content": self.system_template.format(
                workdir=self.session.workdir,
                mcp=mcp,
                minutes=int(left / 60) if left else "unlimited",
            ),
        },
        {
            "role": "user",
            "content": self.user_content or self.session.instruction,
        },
    ]
    return await self.loop()

  async def resume(self, note: str) -> str:
    """Continues this conversation after it ended: the note says what is missing.

    The caller first moves the session's deadline; the whole context (what was
    read, built and learned) carries over, unlike a fresh agent.
    """
    left = self.session.time_left()
    self.finish_margin = (
        FINISH_MARGIN_SEC
        if left is None
        else min(FINISH_MARGIN_SEC, max(left, 0) / 4)
    )
    self.checks = 0
    self.messages.append({"role": "user", "content": note})
    return await self.loop()

  async def loop(self) -> str:
    """The tool-calling loop over self.messages, until the step ends."""
    # head: the text of an answer cut off at the output limit
    nudges, head = 0, ""
    while True:
      left = self.session.time_left()
      if left is not None and left < self.finish_margin:
        return await self.finish("Time is almost up.")
      try:
        reply = await self.complete(head=head)
      except OutOfTime:
        return await self.finish(
            "Time is almost up, and the model is not answering."
        )
      # what it streamed is the answer if the summary call fails too
      except CutOff:
        return await self.finish("Time is almost up.")
      arguments = [parse_arguments(call) for call in reply.calls.values()]
      if reply.text or reply.calls:
        # A turn with neither (its output went to hidden reasoning, or a content
        # filter stopped it) is not sent back: endpoints refuse an assistant
        # message with null content and no tool calls.
        self.messages.append(reply.message())
      text = visible(head + reply.text)
      if text:
        self.session.final_message = text
      await self.trace_turn(reply, arguments)
      if not reply.calls:
        if visible(reply.text) and reply.finish == "length":
          # cut off at the output limit: ask for the rest, and reset the
          # empty-turn count
          nudges, head = 0, head + reply.text
          self.messages.append({
              "role": "user",
              "content": (
                  f"Your reply was cut off at the {self.max_output}-token"
                  " output limit. Continue where it stopped, and put long"
                  " content in files with write_file rather than in a reply."
              ),
          })
          continue
        if visible(reply.text) or nudges >= 2:
          gap = None
          if self.check is not None and self.checks < MAX_CHECKS:
            try:
              gap = await self.check(text or "")
            except Exception:  # pylint: disable=broad-except
              gap = None
          if gap:
            self.checks += 1
            nudges = 0
            self.messages.append({
                "role": "user",
                "content": (
                    f"This step is not finished: still missing {gap}. Produce"
                    " it now: your next tool calls should create it, not read"
                    " more; then end with the output this step requires."
                ),
            })
            continue
          review = getattr(self, "pre_finish_review", None)
          if review and (self.session.time_left() or 0) > 240:
            self.pre_finish_review = None
            try:
              note = await asyncio.wait_for(review(), 70)
            except Exception as exc:
              await self.session.log("builder_review: unavailable "+type(exc).__name__)
              note = ""
            if note:
              self.messages.append({"role":"user","content":note})
              nudges, head = 0, ""
              continue
          if self.crosscheck:
            note = self.crosscheck.challenge(self.session.time_left())
            if note:
              await self.session.log("crosscheck: followup" if self.crosscheck.followed_up
                                     else "crosscheck: challenge")
              self.messages.append({"role":"user","content":note})
              nudges, head = 0, ""
              continue
            for domain in self.crosscheck.domains:
              outcome = self.crosscheck.results.get(domain, "unanswered")
              await self.session.log(f"crosscheck: domain={domain} outcome={outcome}")
          return text or self.session.final_message
        nudges += 1  # only consecutive empty turns end the run
        await self.session.log(f"empty turn {nudges} (finish {reply.finish})")
        if reply.finish == "length" and self.stalls < STALL_MAX:
          # r5b/r7b data-center: every turn spent the whole output limit on hidden reasoning (finish=length, no text,
          # no call), the turn was dropped with its reasoning and the same thinking restarted, ~10 min per cycle for
          # 2.5 h. Keep the tail of the reasoning, lower the effort until the next tool call, demand an action now.
          self.stalls += 1
          nudges -= 1  # a recovered stall is not an empty turn
          await self.stall_recover(reply, text)
          continue
        if nudges >= 2:
          try:
            if await self.compact():
              await self.session.log("empty turns: context compacted")
          except Exception:  # pylint: disable=broad-except
            pass
        self.messages.append({
            "role": "user",
            "content": (
                "Continue the task; when it is done, answer with "
                "your summary of the deliverables."
            ),
        })
        continue
      nudges, head = 0, ""
      self.restore_effort()
      for call, args in zip(reply.calls.values(), arguments):
        result = (
            await self.run_tool(call["name"], args)
            if isinstance(args, dict)
            else args
        )
        if reply.finish == "length" and isinstance(args, str):
          result += (
              f" Your reply hit the {self.max_output}-token output limit; write"
              " large files in parts."
          )
        self.messages.append(
            {"role": "tool", "tool_call_id": call["id"], "content": result}
        )
      left = self.session.time_left()
      if left is not None:
        self.messages[-1]["content"] += f"\n[{int(left // 60)} minutes left]"
      if (self.milestone is not None and self.check is not None
          and time.monotonic() >= self.milestone):
        self.milestone = None
        try:
          gap = await self.check("")
        except Exception:  # pylint: disable=broad-except
          gap = None
        try:  # thinsmoke: the forced draft left no trace in the harness log
          await self.session.log("milestone: " + (f"forced-draft note sent, {str(gap)[:160]}" if gap else "deliverables complete"))
        except Exception:  # pylint: disable=broad-except
          pass
        if gap:
          # still missing: check again halfway through what is left
          rest = self.session.time_left()
          if rest is not None and rest > 600:
            self.milestone = time.monotonic() + rest / 2
          self.messages[-1]["content"] += (
              f"\n[Time check: a complete first version of every deliverable should"
              f" exist by now, but {gap}. Write a complete, valid version now, even"
              " if rough, then improve it.]"
          )
      await self.poll_inject()
      if self.images:
        self.attach_images()
      if self.prompt_tokens > self.compact_at():
        await self.compact()

  async def stall_recover(self, reply: Any, text: str) -> None:
    """After a turn that spent the whole output limit on reasoning: keep the reasoning's tail as an assistant note,
    step the reasoning effort down one level (restored after the next tool call), and ask for a tool call now,
    naming what is still missing when the step has a completion check."""
    tail = (reply.reasoning or "").strip()[-STALL_KEEP_CHARS:]
    if tail:
      self.messages.append({"role": "assistant", "content": "(my reasoning so far, cut at the output limit) " + tail})
    lowered = self.lower_effort()
    gap = None
    if self.check is not None and self.checks < MAX_CHECKS:
      try:
        gap = await self.check(text or "")
      except Exception:  # pylint: disable=broad-except
        gap = None
    await self.session.log(f"stall: kept {len(tail)} reasoning chars, effort {lowered or 'unchanged'}")
    self.messages.append({"role": "user", "content": (
        f"Your last reply spent the whole {self.max_output}-token output on reasoning and made no tool call, so"
        " nothing was done. Act now: within a few thousand tokens, call a tool. Write the simplest valid version of"
        " the next missing deliverable with a script, run it, then improve it step by step."
        + (f" Still missing: {gap}" if gap else ""))})

  def lower_effort(self) -> str | None:
    """Steps reasoning_effort down one level (max > high > medium > low); returns the new level."""
    cur = self.effort.get("reasoning_effort") if self.effort else None
    if cur not in EFFORT_STEPS or cur == EFFORT_STEPS[-1]:
      return None
    if self.effort_saved is None:
      self.effort_saved = cur
    new = EFFORT_STEPS[EFFORT_STEPS.index(cur) + 1]
    self.effort["reasoning_effort"] = new
    return new

  def restore_effort(self) -> None:
    if self.effort_saved is not None and self.effort:
      self.effort["reasoning_effort"] = self.effort_saved
    self.effort_saved = None

  async def poll_inject(self) -> None:
    """Asks inject() for text to add to the latest tool result, at most every INJECT_EVERY seconds."""
    if self.inject is None or time.monotonic() < self.inject_at:
      return
    self.inject_at = time.monotonic() + INJECT_EVERY
    try:
      extra = await self.inject()
    except Exception:  # pylint: disable=broad-except
      extra = ""
    if extra is not None:
      if isinstance(extra, tuple):  # (text,): keep asking, more reminders may follow
        extra = extra[0]
      else:
        self.inject = None
      if extra:
        self.messages[-1]["content"] += "\n" + extra

  async def drop_images(self, status: int) -> bool:
    """When a call that carries an image is refused (4xx at once, 5xx the second time), goes on without images: the
    task must not stop because the endpoint does not take them now. True if the call can be repeated as text."""
    carried = [m for m in self.messages if m.get("role") == "user" and isinstance(m.get("content"), list)]
    if not carried or status in (401, 403, 408, 409, 429):
      return False
    self.image_fails = getattr(self, "image_fails", 0) + 1
    if status >= 500 and self.image_fails < 2:
      return False
    for m in carried:
      m["content"] = ("The images cannot be shown now (the model endpoint does not accept them). Work from the text and"
                      " geometry in the files instead: pdftotext -layout, pdfplumber words with positions, ezdxf, OCR if"
                      " installed. Where a drawing cannot be read, say so.")
    self.tools = [t for t in self.tools if t["function"]["name"] != "view_image"]
    await self.session.log(f"vision: off for this conversation (http {status})")
    return True

  def attach_images(self) -> None:
    """Sends the images view_image prepared as one user message, and turns images sent
    earlier into text placeholders (each image is paid for once, not on every turn)."""
    for m in self.messages:
      if m.get("role") == "user" and isinstance(m.get("content"), list):
        m["content"] = " ".join(p.get("text", "") for p in m["content"] if p.get("type") == "text") \
            + " [image shown earlier, no longer attached]"
    parts = [{"type": "text", "text": "The image(s) you asked to view with view_image:"}]
    for label, url in self.images:
      parts += [{"type": "text", "text": label}, {"type": "image_url", "image_url": {"url": url}}]
    self.messages.append({"role": "user", "content": parts})
    self.images = []

  async def trace_turn(self, reply: Any, arguments: list[Any]) -> None:
    """Appends one turn (text and tool calls, shortened) to the trace file."""
    if not self.trace:
      return
    path, _, label = self.trace.partition("|")
    parts = []
    said = " ".join(visible(reply.text or "").split())
    if said:
      parts.append(f"SAYS: {said[:600]}")
    for call, args in zip(reply.calls.values(), arguments):
      shown = args if isinstance(args, str) else json.dumps(args)[:400]
      parts.append(f"CALLS {call['name']}: {shown}")
    if not parts:
      parts.append("(empty turn)")
    line = f"{time.strftime('%H:%M:%S', time.gmtime())} [{label}] " + " || ".join(parts)
    try:
      await self.session.exec(
          f"printf '%s\\n' {shlex.quote(line[:1500])} >> {shlex.quote(path)}", 20
      )
    except Exception:  # pylint: disable=broad-except
      pass

  async def finish(self, why: str) -> str:
    """Prompts the model for a final summary without tools when time is up.

    Args:
      why: Reason string prepended to the wrap-up prompt.

    Returns:
      The final summary text, falling back to `self.session.final_message`.
    """
    self.messages.append({
        "role": "user",
        "content": (
            f"{why} Stop working now and answer with your final "
            "summary: what you delivered, where, and the key results."
        ),
    })
    left = self.session.time_left()
    # the summary call gets taskbridge.time_share(left, 30) seconds, and at
    # least 5
    reserve = (
        0 if left is None else left - max(5, taskbridge.time_share(left, 30))
    )
    try:
      text = visible(
          (
              await self.complete(tool_choice="none", reserve=reserve, head="")
          ).text
      )
    except (CutOff, openai.OpenAIError, OutOfTime):
      text = ""
    return text or self.session.final_message

  async def connect_mcp(self) -> str:
    """Connects to the task's MCP servers and registers their tools.

    Exposes a small set of MCP tools directly as OpenAI functions; for larger
    tool sets, lists their names in the system prompt and exposes `mcp_find`
    and `mcp_call`.

    Returns:
      The system-prompt section describing the available MCP tools.
    """
    for spec in self.session.mcp_servers:
      server = MCPServer(self.session, spec)
      try:
        await server.start()
      except (taskbridge.TaskError, RuntimeError, ValueError) as exc:
        await self.session.log(f"MCP server {server.name} unavailable: {exc}")
        continue
      for t in server.tools:
        name = re.sub(r"[^A-Za-z0-9_-]", "_", f"{server.name}__{t['name']}")
        self.mcp[unique_name(name, self.mcp)] = (server, t)
      await self.session.log(
          f"MCP server {server.name}: {len(server.tools)} tools"
      )
    if not self.mcp:
      return ""
    functions = [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": (t.get("description") or t["name"])[:1024],
                "parameters": (
                    {
                        k: v
                        for k, v in (t.get("inputSchema") or {}).items()
                        if k != "$schema"
                    }
                    or {"type": "object", "properties": {}}
                ),
            },
        }
        for name, (_, t) in self.mcp.items()
    ]
    if (
        len(json.dumps(functions)) <= DIRECT_MCP_CHARS
        and len(self.tools) + len(functions) <= MAX_TOOLS
    ):
      self.tools += functions
      return MCP_DIRECT
    self.tools += MCP_TOOLS
    servers: dict[str, list[str]] = {}
    for name, (server, _) in self.mcp.items():
      servers.setdefault(server.name, []).append(name)
    return MCP_CATALOG.format(
        catalog="\n".join(
            f"{s}: {', '.join(names)}" for s, names in servers.items()
        )
    )

  def find_mcp(self, query: str) -> str:
    """Finds MCP tools matching `query` and formats their schemas.

    Returns as many matching tool schemas as fit within `TOOL_RESULT_CHARS`
    (always at least one, without truncating any individual schema).

    Args:
      query: Tool name or search keywords.

    Returns:
      Formatted descriptions and JSON parameter schemas of matching tools.
    """
    words = [w for w in re.split(r"[^a-z0-9]+", query.lower()) if w]

    def score(item):
      name, (_, t) = item
      text = f"{name} {t.get('description') or ''}".lower()
      return (
          (query == name) * 100
          + sum(w in name.lower() for w in words) * 3
          + sum(w in text for w in words)
      )

    best = [
        item
        for item in sorted(self.mcp.items(), key=score, reverse=True)[:8]
        if score(item) > 0
    ]
    if not best:
      return (
          f"no tool matches {query!r}; the names are listed in the system"
          " prompt"
      )
    found = [
        f"{name}: {(t.get('description') or '')[:400]}\nparameters:"
        f" {json.dumps(t.get('inputSchema') or {})}"
        for name, (_, t) in best
    ]
    while len(found) > 1 and len("\n\n".join(found)) > TOOL_RESULT_CHARS:
      found.pop()
    return "\n\n".join(found)

  async def complete(
      self,
      tool_choice: str = "auto",
      reserve: float | None = None,
      head: str | None = None,
  ) -> Reply:
    """Streams one model completion with retries and context-limit recovery.

    Stops streaming `reserve` seconds before the task deadline. Automatically
    adapts token limit parameters, shrinks output ceilings, or compacts the
    conversation when the endpoint reports a context-length error.

    Args:
      tool_choice: OpenAI `tool_choice` value (`"auto"` or `"none"`).
      reserve: Seconds before the task deadline at which to cut off the call.
      head: Prefix text from a prior length-truncated reply, if continuing.

    Returns:
      The completed `Reply` object.

    Raises:
      OutOfTime: If a transient error occurs and there is not enough time left
        to wait and retry.
      CutOff: If the response is still streaming when `reserve` is reached.
      openai.APIError: If a non-retryable API error occurs or retries are
        exhausted.
      StreamCut: If every stream, retries included, ends without a finish
        reason.
    """
    reserve = self.finish_margin if reserve is None else reserve
    waits = iter(RETRY_WAITS)
    paced_retries = 0
    while True:
      try:
        await throttle(self.session, reserve)
        reply = await self.stream(self.messages, tool_choice, reserve, head)
        if reply.finish is None:
          raise StreamCut("the stream ended without a finish reason")
        await self.record(reply)
        rate_limited.n = 0
        return reply
      except openai.APIStatusError as exc:
        if await self.drop_images(exc.status_code):
          continue
        if exc.status_code == 400 and await self.remedy(str(exc)):
          continue
        if not (exc.status_code in (408, 409, 429) or exc.status_code >= 500):
          raise
        failure = exc
        after = retry_after(exc) if exc.status_code in (429, 503) else 0
        if exc.status_code == 429:
          # a rate limit clears with time: wait as long as the task allows
          # rather than giving up after the fixed retry schedule
          left = self.session.time_left()
          headers = getattr(getattr(exc,"response",None),"headers",{}) or {}
          if headers.get("x-ple-paced")=="1" and after>0:
            paced_retries += 1
            if paced_retries>5:
              raise OutOfTime("local relay retry budget exhausted") from exc
            wait = after
          else:
            wait = max(after, 30 + 30 * min(rate_limited.n, 4)) + random.uniform(0, 3)
          rate_limited.n += 1
          if MIN_INTERVAL > 0 or after:
            rate_limited.until = max(rate_limited.until, time.monotonic() + wait)
          if left is not None and left - wait <= reserve:
            raise OutOfTime("rate limited (429) until beyond reserve") from exc
          await self.session.log(f"rate limited (429); again in {wait:.1f}s")
          await asyncio.sleep(wait)
          continue
        if after:
          rate_limited.until = max(rate_limited.until, time.monotonic() + after)
      except StreamBadRequest as exc:
        if await self.remedy(str(exc)):
          continue
        raise
      # a connection error, a timeout, or a stream that errored or ended early
      except (openai.APIError, StreamCut) as exc:
        failure = exc
      wait = next(waits, None)
      if wait is None:
        raise failure
      left = self.session.time_left()
      if left is not None and left - wait < reserve:
        await self.session.log(
            f"model call failed ({str(failure)[:300]}); no time left to wait"
            f" {wait}s"
        )
        raise OutOfTime(str(failure)[:300]) from failure
      await self.session.log(
          f"model call failed ({str(failure)[:300]}); again in {wait}s"
      )
      await asyncio.sleep(wait)

  async def remedy(self, error: str) -> bool:
    """Adjusts request parameters for the next call after a bad request.

    Args:
      error: The error message returned by a 400 response or stream failure.

    Returns:
      True if the request parameters were adjusted and the call can be retried.
    """
    if CONTEXT_FULL.search(error):
      # The conversation does not fit. Try in this order:
      # 1. fewer output tokens, when the error shows that alone makes room
      #    (restored as the prompt shrinks);
      # 2. compact() what the model has already read;
      # 3. fewer output tokens anyway, when the error did not give the
      #    prompt's size;
      # 4. cut_unread(), the tool results the model has not read yet.
      sent, measured = self.max_output, self.learn_context(error)
      if (
          measured
          and self.room() >= MIN_OUTPUT
          and self.output_limit() < sent
      ):
        return True
      return bool(
          await self.compact(force=True)
          or (not measured and self.output_limit() < sent)
          or self.cut_unread()
      )
    return (
        self.use_responses(error)
        or self.use_max_tokens(error)
        or self.drop_effort(error)
        or self.shrink_output(error)
    )

  def use_responses(self, error: str) -> bool:
    """Switches to the Responses API if a Chat Completions 400 points there.

    Args:
      error: Error message string from a 400 `APIStatusError`.

    Returns:
      `True` if calls now go to the Responses API.
    """
    if self.responses or not RESPONSES_ONLY.search(error):
      return False
    self.responses = True
    return True

  def use_max_tokens(self, error: str) -> bool:
    """Switches to `max_tokens` if `error` rejects `max_completion_tokens`.

    Args:
      error: Error message string from a 400 `APIStatusError`.

    Returns:
      `True` if the token limit parameter was switched to `max_tokens`.
    """
    if (
        self.token_limit != "max_completion_tokens"
        or "max_completion_tokens" not in error
        or not UNSUPPORTED.search(error)
    ):
      return False
    self.token_limit = "max_tokens"
    return True

  def drop_effort(self, error: str) -> bool:
    """Stops sending `reasoning_effort` once an endpoint refuses it.

    A model without reasoning, or a server that does not know the parameter,
    answers `400` naming it (`reasoning.effort` on the Responses API).

    Args:
      error: Error message string from a 400 `APIStatusError`.

    Returns:
      `True` if `reasoning_effort` was being sent and is now dropped.
    """
    if not self.effort or not re.search(r"reasoning[._]effort", error):
      return False
    self.effort = {}
    return True

  def shrink_output(self, error: str) -> bool:
    """Lowers `output_ceiling` when `error` indicates a smaller output limit.

    Args:
      error: Error message string from a 400 `APIStatusError`.

    Returns:
      `True` if `output_ceiling` was reduced, else `False`.
    """
    if UNSUPPORTED.search(error):
      return False
    limit = re.search(r"(\d+)\s*\(exclusive\)", error)
    stated = re.search(
        r"at most (\d+)|(\d+), which is the maximum|maximum (?:allowed"
        r" )?(?:number of )?(?:output|"
        r"completion) tokens (?:is |of )?(\d+)",
        error,
        re.I,
    )
    if limit:
      new = int(limit.group(1)) - 1
    elif stated:
      new = int(next(g for g in stated.groups() if g))
    elif re.search(
        r"max_?(completion_)?tokens|maxOutputTokens|output tokens", error, re.I
    ):
      new = self.max_output // 2
    else:
      return False
    if new >= self.max_output or new < MIN_OUTPUT:
      return False
    self.output_ceiling = new
    return True

  def learn_context(self, error: str) -> bool:
    """Extracts context window and prompt token counts from `error`.

    Args:
      error: Error message string from a context-length `APIStatusError`.

    Returns:
      `True` if both `context_window` and `prompt_tokens` are now known.
    """
    window, prompt = WINDOW_RE.search(error), PROMPT_RE.search(error)
    if window:
      self.context_window = int(next(g for g in window.groups() if g))
    if prompt:
      self.prompt_tokens = int(next(g for g in prompt.groups() if g))
    return bool(prompt and self.context_window)

  def room(self) -> int | None:
    """Returns remaining output token capacity in the known context window.

    Returns:
      Available tokens beside the prompt, or `None` if the window size is
      unknown.
    """
    return (
        self.context_window - self.prompt_tokens - CONTEXT_MARGIN
        if self.context_window
        else None
    )

  def output_limit(self) -> int:
    """Computes the max output tokens to request on the next completion call.

    Returns:
      `output_ceiling`, clamped down to `room()` when known (never below
      `MIN_OUTPUT`).
    """
    room = self.room()
    return (
        self.output_ceiling
        if room is None
        else max(MIN_OUTPUT, min(self.output_ceiling, room))
    )

  def compact_at(self) -> int:
    """Returns the prompt token threshold at which to trigger compaction.

    Returns:
      `COMPACT_AT_TOKENS`, or a lower threshold when the known context window
      requires more room for output.
    """
    if not self.context_window:
      return COMPACT_AT_TOKENS
    room = min(self.output_ceiling, self.context_window // 2)
    return max(
        self.context_window // 4,
        min(COMPACT_AT_TOKENS, self.context_window - room - CONTEXT_MARGIN),
    )

  def estimate_prompt_tokens(self) -> int:
    """Estimates prompt token count at four JSON characters per token.

    Skips `output_items`, which repeat a Responses API turn's text and calls
    plus encrypted reasoning whose length does not track its token count.

    Returns:
      Estimated number of tokens in `self.messages`.
    """
    return (
        sum(
            len(json.dumps({k: v for k, v in m.items() if k != "output_items"}))
            for m in self.messages
        )
        // 4
    )

  async def stream(
      self,
      messages: list[dict[str, Any]],
      tool_choice: str,
      reserve: float,
      head: str | None = None,
  ) -> Reply:
    """Streams a single chat completion call up to `reserve` seconds before end.

    If `head` is provided and the stream is cut off or cancelled, updates
    `self.session.final_message` with `visible(head + reply.text)`.

    Args:
      messages: Conversation message list to send.
      tool_choice: OpenAI `tool_choice` setting (`"auto"` or `"none"`).
      reserve: Seconds to hold back before the session deadline.
      head: Prefix text from an earlier truncated response, or `None`.

    Returns:
      The accumulated `Reply` instance.

    Raises:
      CutOff: If the stream times out at `left - reserve`.
      asyncio.CancelledError: If the task is cancelled during streaming.
    """
    left = self.session.time_left()
    self.max_output = self.output_limit()
    reply = Reply()

    async def read():
      if self.responses:
        await self.respond(reply, messages, tool_choice)
        return
      stream = await client.chat.completions.create(
          model=MODEL,
          messages=marked(messages),
          tools=self.tools,
          tool_choice=tool_choice,
          stream=True,
          stream_options={"include_usage": True},
          **self.effort,
          **{self.token_limit: self.max_output},
      )
      async for chunk in stream:
        reply.usage = chunk.usage or reply.usage
        if not chunk.choices:
          continue
        delta = chunk.choices[0].delta
        reply.finish = chunk.choices[0].finish_reason or reply.finish
        reply.text += delta.content or ""
        reply.reasoning += (
            getattr(delta, "reasoning_content", None)
            or getattr(delta, "reasoning", None)
            or ""
        )
        reply.extra = merged(reply.extra, extra_fields(delta, DELTA_FIELDS))
        for part in delta.tool_calls or []:
          reply.add_call(part)

    try:
      await asyncio.wait_for(read(), None if left is None else left - reserve)
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
      if head is not None:
        self.session.final_message = (
            visible(head + reply.text) or self.session.final_message
        )
      if isinstance(exc, asyncio.CancelledError):
        raise
      raise CutOff() from None
    except openai.APIError as exc:
      # the SDK raises an error sent inside a chat stream as an APIError
      said = {
          "message": getattr(exc, "message", None) or str(exc),
          "type": getattr(exc, "type", None),
          "code": getattr(exc, "code", None),
      }
      if isinstance(exc, openai.APIStatusError) or isinstance(
          stream_error(said), StreamCut
      ):
        raise
      raise StreamBadRequest(said["message"]) from exc
    for n, call in reply.calls.items():
      call["id"] = call["id"] or f"call_{n}_{len(self.messages)}"
      # some open models leak chat-template tokens into it
      call["name"] = call["name"].split("<|")[0].strip()
    return reply

  async def respond(
      self, reply: Reply, messages: list[dict[str, Any]], tool_choice: str
  ) -> None:
    """Streams a single Responses API call into `reply`.

    Keeps the conversation in Chat Completions format and converts it on each
    call via `response_input`. Because `store=False`, each response's output
    items (including encrypted reasoning) are saved and echoed back on
    subsequent turns. If the stream ends before `response.completed` or
    `response.incomplete`, `reply.finish` remains `None` so the call is retried.

    Args:
      reply: The `Reply` to populate as events arrive.
      messages: Conversation message list to send.
      tool_choice: `"auto"` or `"none"`.

    Raises:
      StreamCut: If the stream reports a transient error.
      StreamBadRequest: If the stream reports a non-retryable bad request.
    """
    effort = self.effort.get("reasoning_effort")
    stream = await client.responses.create(
        model=MODEL,
        input=response_input(messages),
        tools=[
            {"type": "function", **t["function"], "strict": False}
            for t in self.tools
        ],
        tool_choice=tool_choice,
        stream=True,
        store=False,
        include=["reasoning.encrypted_content"],
        max_output_tokens=self.max_output,
        **({"reasoning": {"effort": effort}} if effort else {}),
    )
    async for event in stream:
      kind = getattr(event, "type", "")
      if kind == "response.output_text.delta":
        reply.text += event.delta or ""
      elif kind in ("error", "response.failed"):
        raise stream_error(
            getattr(getattr(event, "response", None), "error", None) or event
        )
      elif kind in ("response.completed", "response.incomplete"):
        done = event.response
        items = [i.model_dump(exclude_none=True) for i in done.output or []]
        reply.extra = {"output_items": items}
        reply.text = "".join(
            part.get("text", "")
            for item in items
            if item.get("type") == "message"
            for part in item.get("content") or []
            if part.get("type") == "output_text"
        )
        for item in items:
          if item.get("type") == "function_call":
            reply.calls[len(reply.calls)] = {
                "id": item.get("call_id") or "",
                "name": item.get("name") or "",
                "arguments": item.get("arguments") or "",
                "extra": {},
                "function_extra": {},
            }
        reply.usage = chat_usage(done.usage)
        reason = getattr(done.incomplete_details, "reason", None)
        if kind == "response.completed":
          reply.finish = "tool_calls" if reply.calls else "stop"
        else:
          reply.finish = reason if reason == "content_filter" else "length"

  async def record(self, reply: Reply) -> None:
    """Updates `prompt_tokens` from `reply` and reports token usage.

    Args:
      reply: Completed `Reply` from `stream()`.
    """
    if reply.usage is None:
      self.prompt_tokens = self.estimate_prompt_tokens()
      return
    self.prompt_tokens = reply.usage.prompt_tokens or 0
    await self.report(reply)

  async def report(self, reply: Reply) -> None:
    """Reports token usage from `reply` to the evaluator session if present.

    Args:
      reply: Completed `Reply` whose `usage` should be reported.
    """
    usage = reply.usage
    if usage is None:
      return
    cached = (
        getattr(
            getattr(usage, "prompt_tokens_details", None), "cached_tokens", 0
        )
        or 0
    )
    await self.session.usage(
        MODEL, usage.prompt_tokens or 0, usage.completion_tokens or 0, cached
    )

  async def run_tool(self, name: str, args: dict[str, Any]) -> str:
    """Dispatches a tool call by `name` and returns its clipped text output.

    Args:
      name: Tool function name (`bash`, `read_file`, `write_file`, `edit_file`,
        `mcp_find`, `mcp_call`, or a direct MCP tool name).
      args: Parsed tool arguments dictionary.

    Returns:
      The tool output or error string.
    """
    if name == "record_review" and getattr(self, "review_records", None) is not None:
      import assurance
      return assurance.record_review(self.review_records, args)
    if name == "run_engineering_model" and getattr(self,"engineering_jobs",False):
      import engineering_jobs
      import time
      try:
        raw=args["job"]
        if not isinstance(raw,str) or len(raw)>131072:
          raise ValueError("expected bounded job JSON string")
        job=engineering_jobs.loads(raw)
        result=await asyncio.to_thread(engineering_jobs.execute,job,time.monotonic()+10)
        status=result["status"]
        if result.get("sensitivity",{}).get("status","converged")!="converged":
          status="unknown"
        domain=job["domain"]
        profile={"les_mesh":"cfd","structural_beam":"structural","hydraulic_pipe":"hydraulic"}.get(domain,domain)
        if self.crosscheck and profile in self.crosscheck.domains:
          self.crosscheck.record(profile,json.dumps(dict(result,status=status,
                                                        inspect_geometry=engineering_jobs.shortfall(result))))
        await self.session.log(f"specialist: domain={domain} result="+("computed" if status=="converged" else "unverified"))
        queue=getattr(self.session,"engineering_job_store",None)
        queued=False
        if queue is not None:
          candidate=dict(queue)
          candidate[job["id"]]=job
          if len(candidate)<=12 and len(json.dumps(candidate,allow_nan=False))<=48000:
            queue.clear()
            queue.update(candidate)
            queued=True
        await self.session.log("engineering model: status="+status+" queued="+str(int(queued)))
        result["queued_for_replay"]=queued
        encoded=json.dumps(result,allow_nan=False)
        if len(encoded)>60000:
          return json.dumps(dict(status=status,queued_for_replay=queued,
                                 note="Output too large for tool response; split the model or use smaller batches."))
        return encoded
      except (ValueError,KeyError,TypeError,ArithmeticError,IndexError,RecursionError) as exc:
        await self.session.log("engineering model: invalid")
        return "Model unverified: "+str(exc)[:140]
    if name == "compile_source_check" and getattr(self,"engineering_jobs",False):
      import requirement_checks
      try:
        rid=requirement_checks.mapping(self.memory,args["source_id"],args["selector"],
                                        self.session.engineering_paths)
        return "Compiled "+rid+"; run verify_engineering on the actual output. Scope remains subject to source review."
      except (ValueError,KeyError,TypeError,AttributeError) as exc:
        return "Unverified: "+str(exc)[:140]
    if name == "skip_crosscheck" and getattr(self, "crosscheck", None):
      domain, reason = args.get("domain"), args.get("reason")
      if domain not in self.crosscheck.domains or reason not in ("missing_inputs","outside_scope","incompatible_basis"):
        return "error: select an offered domain and reason"
      if domain in self.crosscheck.results:
        return "Already recorded. Use the calculator for a revised check."
      self.crosscheck.results[domain] = reason
      return "Recorded as unverified. Use an appropriate independent method where possible."
    batch_domain = getattr(self, "batch_tools", {}).get(name)
    if batch_domain or name in getattr(self, "domain_tools", {}):
      import specialists
      domain = batch_domain or self.domain_tools[name]
      try:
        result = (specialists.batch(domain, args) if batch_domain
                  else specialists.run(domain, args))
        if self.crosscheck:
          self.crosscheck.record(domain, result)
        status = "computed" if json.loads(result).get("status","converged")=="converged" else "unverified"
      except (ValueError, TypeError, ArithmeticError) as exc:
        status = "invalid"
        result = "Invalid inputs: " + str(exc)[:120]
      await self.session.log(f"specialist: domain={domain} result={status}")
      if batch_domain and status == "computed":
        counts = json.loads(result)
        await self.session.log(f"batchcheck: domain={domain} expected={counts['required_count']} "
                               f"discrepancies={counts['discrepancies']} failed_rows={counts['failed_rows']} "
                               f"total_mismatch={int(counts.get('total_mismatch', False))}")
      return result
    if name in ("remember_engineering", "recall_engineering", "verify_engineering", "compute_engineering"):
      if getattr(self, "memory", None) is None or (self.read_only and name != "recall_engineering"):
        return "error: unavailable in this phase"
      try:
        if name == "compute_engineering":
          if not hasattr(self.memory, "compute"):
            return "error: unavailable in this phase"
          return self.memory.compute(args["steps"])
        if name == "recall_engineering":
          return self.memory.recall(**args)
        if name == "remember_engineering":
          return self.memory.put(args["records"])
        issues = await self.session.verify_engineering()
        return "\n".join([self.memory.summary(), *issues])
      except (ValueError, KeyError, TypeError) as exc:
        return "error: " + str(exc)[:200]
    if getattr(self, "memory", None) is not None and name not in ("read_file", "view_image", "mcp_find"):
      self.memory.reset_evidence()
    await self.session.log(f"{name} {json.dumps(args)[:400]}")
    try:
      if name == "mcp_call":
        name, args = str(args.get("tool", "")), args.get("arguments") or {}
        args = json.loads(args) if isinstance(args, str) else args
        if name not in self.mcp:
          return f"error: no tool named {name!r}; use mcp_find"
      if name in self.mcp:
        server, t = self.mcp[name]
        return clip(await server.call(t["name"], args))
      if name == "mcp_find":
        return self.find_mcp(str(args.get("query", "")))
      # gpt-oss was trained with built-in tools under other names (apply_patch,
      # python, container.exec) and calls them even when they are not declared
      # (860 undefined apply_patch calls in one published log): honour them
      name, args = tool_alias(name, args)
      allowed = self.only_tools
      if allowed is not None and name == "apply_patch" and "edit_file" in allowed:
        allowed = tuple(allowed) + ("apply_patch",)
      if allowed is not None and name not in allowed:
        return (f"error: {name} is not available in this step; only"
                f" {', '.join(self.only_tools)}: write the deliverable now")
      cmd = str(args.get("command", ""))
      readish = name == "read_file" or (name == "bash" and bool(READISH.match(cmd)) and ">" not in cmd and "tee " not in cmd)
      if self.watch and self.locked and readish and not await self.resumed():
        return ("error: reading is paused: no deliverable has changed in the last"
                f" {self.idle} tool calls. Write what you have now to one of: "
                + ", ".join(posixpath.basename(w) for w in self.watch[:6])
                + " (or run a script that writes it); reading resumes as soon as a deliverable changes")
      if self.outputs and name in ("write_file", "write_workbook", "edit_file"):
        target = posixpath.normpath(str(args.get("path", "")))
        known = target in self.outputs or posixpath.basename(target) in {posixpath.basename(o) for o in self.outputs} \
            or any(target.startswith(o + "/") for o in self.outputs)
        if "/output/" in target + "/" and not known:
          await self.session.log(f"pokayoke: refused write to {target}")
          names = ", ".join(sorted(posixpath.basename(o) for o in self.outputs)[:12])
          return (f"error: {target} is not a deliverable. The output folder holds only the deliverables ({names});"
                  " put scratch files and scripts in /tmp/ple_work")
      handler = {
          "view_image": self.view_image,
          "bash": self.bash,
          "read_file": self.read_file,
          "write_file": self.write_file,
          "write_workbook": self.write_workbook,
          "edit_file": self.edit_file,
          "apply_patch": self.apply_patch,
      }.get(name)
      if not handler:
        return f"error: there is no tool named {name}"
      result = clip(await handler(**args))
      if name in ("write_file", "write_workbook", "edit_file", "apply_patch") and self.expect:
        result += await self.check_written(name, args)
      if self.watch:
        result += await self.watchdog(name, script=name == "bash" and not readish)
      return result
    except taskbridge.TaskError as exc:
      return f"error: {exc}"
    except (
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
        RuntimeError,
    ) as exc:
      return f"error: {type(exc).__name__}: {exc}"

  async def view_image(self, path: str, box: list | None = None, page: int = 1, max_side: int = 1400) -> str:
    """Shows a drawing (PNG/JPG, or one page of a PDF) to the model as an image,
    optionally a region of it (box = x0, y0, x1, y1 in source pixels)."""
    if len(self.images) >= 2:
      return "error: at most 2 images per turn; view the next one after this turn"
    max_side = max(400, min(int(max_side or 1400), 2000))
    q = shlex.quote(path)
    work = "/tmp/ple_work"
    tag = abs(hash((path, str(box), page))) % 10**8
    out = f"{work}/view_{tag}.png"
    src = q
    if path.lower().endswith(".pdf"):
      png = f"{work}/view_page_{tag}"
      prep = (f"mkdir -p {work} && {{ command -v pdftoppm >/dev/null || {{ echo NO_PDFTOPPM; exit 3; }}; }}"
              f" && pdftoppm -png -r 110 -f {int(page)} -l {int(page)} {q} {png} && ls {png}*.png | head -1")
      r = await self.session.exec(prep, 120)
      text = (r.get("output") or "").strip()
      if "NO_PDFTOPPM" in text or not text.endswith(".png"):
        return f"error: could not render {path} page {page} (read its text with pdftotext instead): {text[-300:]}"
      src = shlex.quote(text.splitlines()[-1])
    boxarg = f" --box {' '.join(str(int(v)) for v in box)}" if box and len(box) == 4 else ""
    cmd = (f"mkdir -p {work} && python3 {work}/drawkit.py thumb {src} --max {max_side}{boxarg} --out {out}"
           f" && echo B64MARK && base64 -w0 {out}")
    r = await self.session.exec(cmd, 180)
    text = r.get("output") or ""
    if "B64MARK" not in text:
      return f"error: could not prepare {path}: {text[-400:]}"
    info, _, b64 = text.partition("B64MARK")
    b64 = "".join(b64.split())
    b64 = b64[:b64.find("exit_code")] if "exit_code" in b64 else b64
    if len(b64) > 4_000_000:
      return "error: image too large to send; ask for a region (box) or a smaller max_side"
    label = path + (f" page {page}" if path.lower().endswith(".pdf") else "") + (f" region {list(box)}" if boxarg else "")
    self.images.append((label, "data:image/png;base64," + b64))
    return (f"ok: {label} will be shown to you as an image after this turn ({info.strip()[-200:]}). Box"
            " coordinates are pixels of the source image; ask for a region to read small text.")

  async def deliverable_state(self) -> str:
    """Sizes and modification times of the watched deliverables (and archive members)."""
    files = " ".join(shlex.quote(w) for w in self.watch)
    out = await self.session.exec(f"stat -c '%n %s %y' {files} 2>/dev/null; true", 30)
    return out.get("output") or ""

  async def resumed(self) -> bool:
    """While reading is paused: True (and reading resumes) once a deliverable changed."""
    now = await self.deliverable_state()
    if now != self.snap:
      self.snap, self.idle, self.locked = now, 0, False
      await self.session.log("watchdog: a deliverable changed, reading resumed")
      return True
    return False

  async def watchdog(self, name: str, script: bool = False) -> str:
    """Counts tool calls since a deliverable last changed; nudges, then pauses reading."""
    if self.snap is None:
      self.snap = await self.deliverable_state()
    if name in ("write_file", "write_workbook", "edit_file", "apply_patch"):
      self.idle, self.locked = 0, False
      self.snap = await self.deliverable_state()
      return ""
    self.idle += 1
    if self.idle < WATCH_NUDGE or (self.idle % 5 and self.idle not in (WATCH_NUDGE, WATCH_LOCK) and not script):
      return ""
    now = await self.deliverable_state()
    if now != self.snap:  # a script wrote a deliverable
      self.snap, self.idle, self.locked = now, 0, False
      return ""
    targets = ", ".join(posixpath.basename(w) for w in self.watch[:6])
    if self.idle >= WATCH_LOCK and not self.locked:
      self.locked = True
      self.watch_fired += 1
      await self.session.log(f"watchdog: reading paused after {self.idle} calls with no deliverable change")
      return (f"\n[watchdog] {self.idle} tool calls and no deliverable has changed. Reading is now paused"
              f" until you write one of: {targets}. Write your best version now; you can refine it after.")
    if self.idle == WATCH_NUDGE:
      self.watch_fired += 1
      await self.session.log(f"watchdog: nudge after {self.idle} calls with no deliverable change")
      return (f"\n[watchdog] {self.idle} tool calls since a deliverable last changed. Stop gathering:"
              f" write a first version of one of {targets} now (a script that writes it counts).")
    return ""

  async def write_workbook(self, path: str, sheets: Any) -> str:
    """Writes an .xlsx in the container with openpyxl ('=' cells are formulas)."""
    if isinstance(sheets, str):
      sheets = json.loads(sheets)
    if not isinstance(sheets, dict) or not sheets:
      return "error: sheets must map sheet names to lists of rows"
    script = (
        "import json, os, sys\n"
        "from openpyxl import Workbook\n"
        "path, sheets = sys.argv[1], json.load(open(sys.argv[2]))\n"
        "if os.path.exists(path):\n"
        "  # replace only the sheets given; keep the others (a register sheet written\n"
        "  # earlier must survive a later write of the data sheets)\n"
        "  from openpyxl import load_workbook\n"
        "  wb = load_workbook(path)\n"
        "else:\n"
        "  wb = Workbook(); wb.remove(wb.active)\n"
        "for name, rows in sheets.items():\n"
        "  title = str(name)[:31]\n"
        "  at = wb.sheetnames.index(title) if title in wb.sheetnames else None\n"
        "  if at is not None: wb.remove(wb[title])\n"
        "  ws = wb.create_sheet(title, at)\n"
        "  for r in rows or []: ws.append(list(r) if isinstance(r, (list, tuple)) else [r])\n"
        "os.makedirs(os.path.dirname(path) or '.', exist_ok=True)\n"
        "wb.save(path)\n"
        "print('wrote', path, {k: len(v or []) for k, v in sheets.items()})\n"
    )
    target = self.path(path)
    data = shlex.quote(json.dumps(sheets))
    out = await self.bash(
        f"T=$(mktemp) && printf '%s' {data} > $T && python3 -c {shlex.quote(script)}"
        f" {shlex.quote(target)} $T; rm -f $T", 120
    )
    return out

  def path(self, path: str) -> str:
    """Resolves `path` relative to `self.session.workdir` if not absolute.

    Args:
      path: Absolute or workdir-relative file path.

    Returns:
      The resolved container path string.
    """
    return (
        path
        if path.startswith("/")
        else posixpath.join(self.session.workdir, path)
    )

  async def bash(self, command: str, timeout_sec: int = 120) -> str:
    """Executes `command` with bash in the task container.

    Args:
      command: Shell command string to run.
      timeout_sec: Timeout in seconds, cut to end before the time kept for the
        final summary.

    Returns:
      Formatted exit code and command output string.
    """
    cap = int(self.session.limits.get("exec_timeout_sec") or 600)
    left = self.session.time_left()
    if left is not None:
      cap = min(cap, max(1, int(left - self.finish_margin)))
    result = await self.session.exec(
        command, taskbridge.positive_int(timeout_sec, 120, cap)
    )
    if os.getenv("PLE_COUNCIL")=="1":
      for record in re.findall(r"^ifc_route: status=(?:VERIFIED_SCOPE|UNKNOWN) routes=[0-9]{1,2} pieces=[0-9]{1,4} rejected=[0-9]{1,4}$",
                               result.get("output") or "", re.M)[:5]:
        await self.session.log(record)
      for record in re.findall(r"^search: module=(?:route_search|design_search) status=(?:CANDIDATE|OPTIMAL|UNKNOWN|INFEASIBLE|FEASIBLE) candidates=[0-9]{1,4}$",
                               result.get("output") or "", re.M)[:5]:
        await self.session.log(record)
    note = " (timed out)" if result.get("timed_out") else ""
    return (
        "exit code"
        f" {result['exit_code']}{note}\n{result['output'] or '(no output)'}"
    )

  async def read_file(self, path: str) -> str:
    """Reads a UTF-8 text file from `path` in the task container.

    Args:
      path: File path inside the task container.

    Returns:
      Decoded file contents, or a notice if the file is binary or empty.
    """
    data = await self.session.read_file(self.path(path))
    if b"\0" in data[:8192]:
      return (
          f"{path} is a binary file ({len(data)} bytes); inspect it with bash"
          " (python3, unzip -l, ...)"
      )
    return data.decode("utf-8", "replace") or "(empty file)"

  async def write_file(
      self, path: str, content: str, append: bool = False
  ) -> str:
    """Writes or appends `content` to `path` in the task container.

    Args:
      path: Destination file path inside the task container.
      content: Text content to write.
      append: Whether to append to the file instead of overwriting.

    Returns:
      Confirmation string with the resulting file size in bytes.
    """
    size = await self.session.write_file(
        self.path(path), content, append=bool(append)
    )
    return f"{path} now holds {size} bytes"

  async def check_written(self, name: str, args: dict[str, Any]) -> str:
    """Reads a just-written deliverable back and reports what its spec still lacks."""
    paths = [str(args.get("path") or "")]
    if name == "apply_patch":
      paths = re.findall(r"\*\*\* (?:Add|Update) File:\s*(\S+)", str(args.get("input") or ""))
    notes = []
    for p in paths:
      spec = self.expect.get(posixpath.basename(p))
      if spec is None or (name == "write_file" and args.get("append")):
        continue
      try:
        out = await self.session.exec(
            f"python3 -c {shlex.quote(WRITE_CHECK)} {shlex.quote(self.path(p))}"
            f" {shlex.quote(json.dumps(spec))}", 60)
      except Exception:  # pylint: disable=broad-except
        continue
      text = (out.get("output") or "")
      if "CHECK " in text:
        verdict = text.rsplit("CHECK ", 1)[1].strip()
        notes.append(f"\n[check {posixpath.basename(p)}: {verdict}]")
    return "".join(notes)

  async def apply_patch(self, input: str = "", **extra: Any) -> str:  # pylint: disable=redefined-builtin
    """Applies a '*** Begin Patch' patch (Add / Update / Delete File)."""
    text = input or str(extra.get("patch") or extra.get("content") or "")
    try:
      ops = parse_patch(text)
    except ValueError as exc:
      return f"error: {exc}"
    done = []
    for op in ops:
      path = self.path(op["path"])
      if op["kind"] == "add":
        await self.session.write_file(path, op["content"])
        done.append(f"added {op['path']}")
      elif op["kind"] == "delete":
        await self.session.exec(f"rm -f {shlex.quote(path)}", 30)
        done.append(f"deleted {op['path']}")
      else:
        try:
          body = (await self.session.read_file(path)).decode("utf-8")
        except Exception:  # pylint: disable=broad-except
          return f"error: cannot read {op['path']} to update it"
        try:
          body = apply_hunks(body, op["hunks"])
        except ValueError as exc:
          return f"error in {op['path']}: {exc}"
        target = self.path(op.get("move") or op["path"])
        await self.session.write_file(target, body)
        if op.get("move"):
          await self.session.exec(f"rm -f {shlex.quote(path)}", 30)
        done.append(f"updated {op['path']}")
    return "; ".join(done) or "error: the patch holds no file operation"

  async def edit_file(
      self, path: str, old_text: str, new_text: str, replace_all: bool = False
  ) -> str:
    """Replaces `old_text` with `new_text` in `path` inside the task container.

    Args:
      path: Target file path inside the task container.
      old_text: Substring to search for.
      new_text: Replacement string.
      replace_all: Whether to replace all occurrences instead of requiring one.

    Returns:
      Confirmation string or an error message if `old_text` is missing or
      ambiguous.
    """
    text = (await self.session.read_file(self.path(path))).decode("utf-8")
    count = text.count(old_text) if old_text else 0
    if count == 0:
      return f"error: old_text was not found in {path}"
    if count > 1 and not replace_all:
      return (
          f"error: old_text occurs {count} times in {path}; add context to make"
          " it unique, or set replace_all"
      )
    await self.session.write_file(
        self.path(path),
        text.replace(old_text, new_text, -1 if replace_all else 1),
    )
    return f"replaced {count if replace_all else 1} occurrence(s) in {path}"

  def unread(self) -> list[dict[str, Any]]:
    """Returns tool result messages appended after the last assistant turn.

    Returns:
      List of unread `"tool"` role message dictionaries.
    """
    last = max(
        (n for n, m in enumerate(self.messages) if m["role"] == "assistant"),
        default=0,
    )
    return [m for m in self.messages[last:] if m["role"] == "tool"]

  async def compact(self, force: bool = False) -> bool:
    """Compacts conversation history without modifying unread tool results.

    First truncates older read tool outputs (keeping `KEEP_RECENT_RESULTS`
    unless `force` is `True`). If that is insufficient, summarizes older turns
    via a model call. Claude's thinking blocks stay on the kept turns: a block's
    signature does not depend on the turns before it, and Claude refuses a tool
    loop whose newest turn lost its block.

    Args:
      force: Whether compaction was triggered by a context-full error.

    Returns:
      `True` if any tool results were truncated or turns were summarized.
    """
    unread = {id(m) for m in self.unread()}
    results = [
        (n, m) for n, m in enumerate(self.messages) if m["role"] == "tool"
    ]
    # with `force`, the endpoint's own count of the prompt wins when it is
    # larger: the estimate can run low
    cuts, size = [], max(
        self.estimate_prompt_tokens(), self.prompt_tokens if force else 0
    )
    for n, m in results if force else results[:-KEEP_RECENT_RESULTS]:
      if force and self.context_window and size <= self.compact_at():
        break
      if len(m["content"]) > 600 and id(m) not in unread:
        size -= (len(m["content"]) - 400) // 4
        m["content"] = (
            m["content"][:400]
            + "\n[... removed to save context; run the tool again if needed"
            " ...]"
        )
        cuts.append(n)
    if cuts:
      await self.session.log(f"context: cut {len(cuts)} old tool results")
      self.prompt_tokens = self.estimate_prompt_tokens()
      if (
          not force
          or not self.context_window
          or self.prompt_tokens <= self.compact_at()
      ):
        return True
    cut = len(self.messages) - 6
    # the kept turns must not start with tool results whose call was replaced by
    # the notes
    while cut > 3 and self.messages[cut]["role"] == "tool":
      cut -= 1
    if cut < 10:  # too few turns to be worth a notes call
      return bool(cuts)
    try:
      await throttle(self.session, self.finish_margin)
      notes = await self.stream(
          self.messages[:cut] + [{"role": "user", "content": SUMMARY_PROMPT}],
          "none",
          self.finish_margin,
      )
    except (openai.APIError, StreamCut, asyncio.TimeoutError, OutOfTime) as exc:
      if isinstance(exc, openai.APIStatusError) and exc.status_code in (429, 503):
        rate_limited.until = max(rate_limited.until, time.monotonic() + retry_after(exc))
      await self.session.log(
          f"context: notes failed ({str(exc)[:200] or 'out of time'})"
      )
      return bool(cuts)
    await self.report(notes)
    if notes.finish is None:
      await self.session.log(
          "context: the notes were cut short, so the turns are kept"
      )
      return bool(cuts)
    text = visible(notes.text)
    if not text:
      await self.session.log(
          "context: the notes came back empty, so the turns are kept"
      )
      return bool(cuts)
    if notes.finish == "length":
      text += "\n[the notes were cut off at the output limit]"
    self.messages = (
        self.messages[:2]
        + [{
            "role": "user",
            "content": (
                "Your notes on the work so far (earlier "
                "turns were removed to save context):\n"
                + text
                + ("\nUse recall_engineering for original records. " + self.memory.summary()
                   if getattr(self, "memory", None) is not None else "")
            ),
        }]
        + self.messages[cut:]
    )
    await self.session.log(f"context: replaced {cut - 2} messages with notes")
    self.prompt_tokens = self.estimate_prompt_tokens()
    return True

  def cut_unread(self) -> bool:
    """Truncates unread tool results as a last resort when context is full.

    Clips each unread tool output exceeding `2 * UNREAD_KEEP` to an equal share
    of the remaining context window (or halves it when the window size is
    unknown).

    Returns:
      `True` if at least one unread tool result was shortened, else `False`.
    """
    unread = [m for m in self.unread() if len(m["content"]) > 2 * UNREAD_KEEP]
    if not unread:
      return False
    share = None
    if self.context_window:
      rest = (
          self.estimate_prompt_tokens()
          - sum(len(m["content"]) for m in unread) // 4
      )
      share = (self.compact_at() - rest) * 4 // len(unread)
    for m in unread:
      size = len(m["content"])
      # a share within 100 characters of the size would barely shrink it
      keep = size // 2 if share is None or share >= size - 100 else share
      m["content"] = clip(m["content"], max(UNREAD_KEEP, keep))
    self.prompt_tokens = self.estimate_prompt_tokens()
    return True


async def solve(session: taskbridge.Session) -> str:
  """Runs `Agent` on `session` and returns the final answer.

  Args:
    session: Active task session.

  Returns:
    The final summary string returned by the agent.
  """
  print(
      f"task: workdir {session.workdir}, model {MODEL},"
      f" {len(session.mcp_servers)} MCP server(s)",
      file=sys.stderr,
  )
  return await Agent(session).run()


if __name__ == "__main__":
  taskbridge.run(solve)
