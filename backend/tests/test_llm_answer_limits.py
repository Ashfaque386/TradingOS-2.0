"""How long an AI model may take, and what is kept of a failure (src.agents.llm_router).

Seen 27 Dec 2026: the first study to ask deepseek-v4-pro gave up on it after 30 s, logged the
failure as "", and took its ideas from the small local model. The model needed 258 s, and sends
blank lines while it thinks. The server here does the same.
"""

import asyncio
import json
from contextlib import asynccontextmanager

import httpx
import pytest
from structlog.testing import capture_logs

from src.agents import llm_router
from src.agents.llm_router import (
    LlmCompletionPayload,
    LlmProviderError,
    LlmRouter,
    OllamaClient,
    OpenAiCompatibleClient,
    default_clients,
    reason,
    with_limit,
)
from src.gateway.apply import apply_config_text
from src.gateway.schema import LlmProvider
from tests.test_agents_llm_router import _AlwaysSucceeds, _config_with_order

ANSWER = json.dumps({"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 3}})


@asynccontextmanager
async def thinking(seconds: float | None):
    """A model's server: headers at once, a blank line now and then, the answer after `seconds`
    (None: never)."""

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        def chunk(text: str) -> bytes:
            return f"{len(text):x}\r\n{text}\r\n".encode()

        try:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
            waited = 0.0
            while seconds is None or waited < seconds:
                writer.write(chunk("\n"))
                await writer.drain()
                await asyncio.sleep(0.05)
                waited += 0.05
            writer.write(chunk(ANSWER) + b"0\r\n\r\n")
            await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass  # the client gave up, as it should
        finally:
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    try:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    finally:
        server.close()


def deepseek(url: str, timeout: float) -> OpenAiCompatibleClient:
    return OpenAiCompatibleClient(
        api_key="k", base_url=url, provider_name="deepseek", timeout=timeout
    )


async def test_an_answer_that_comes_after_blank_lines_is_read():
    async with thinking(0.2) as url:
        got = await deepseek(url, 10).complete(model="m", prompt="hi")
    assert (got.text, got.prompt_tokens) == ("ok", 3)


async def test_blank_lines_do_not_keep_a_question_open_for_ever():
    async with thinking(None) as url:
        with pytest.raises(LlmProviderError, match=r"deepseek: no answer within 0\.3 s"):
            await asyncio.wait_for(deepseek(url, 0.3).complete(model="m", prompt="hi"), 5)
        with pytest.raises(LlmProviderError, match=r"ollama: no answer within 0\.3 s"):
            await asyncio.wait_for(OllamaClient(url, 0.3).complete(model="m", prompt="hi"), 5)


async def test_a_failure_is_logged_with_its_reason_and_how_long_it_took(db_session_factory):
    async with db_session_factory() as db:
        await apply_config_text(db, _config_with_order("deepseek", "ollama"), source="t")

    class Dropped:
        async def complete(self, *, model: str, prompt: str) -> LlmCompletionPayload:
            raise httpx.ReadError("")

    async with thinking(None) as url:
        router = LlmRouter(
            clients={
                LlmProvider.DEEPSEEK: deepseek(url, 60),
                LlmProvider.OLLAMA: _AlwaysSucceeds("words"),
            }
        )
        with capture_logs() as logs:  # the caller's limit stands in for the client's own
            got = await router.complete(agent_id="evaluator", prompt="hi", timeout=0.3)
    assert got.text == "words" and got.failed_providers == (LlmProvider.DEEPSEEK,)
    (failed,) = (e for e in logs if e["event"] == "llm_router.provider_failed")
    assert failed["error"] == "deepseek: no answer within 0.3 s" and failed["seconds"] >= 0.3

    router = LlmRouter(
        clients={LlmProvider.DEEPSEEK: Dropped(), LlmProvider.OLLAMA: _AlwaysSucceeds()}
    )
    with capture_logs() as logs:
        await router.complete(agent_id="evaluator", prompt="hi", timeout=5)
        _ = [c async for c in router.stream_complete(agent_id="ceo-chat-interface", prompt="hi")]
    errors = [e["error"] for e in logs if e["event"] == "llm_router.provider_failed"]
    assert errors == ["ReadError", "ReadError"]


def test_deepseek_is_given_time_to_think_and_a_caller_may_give_any_model_more():
    clients = default_clients()
    assert clients[LlmProvider.DEEPSEEK].timeout == llm_router.DEEPSEEK_ANSWER_SECONDS >= 60
    assert clients[LlmProvider.OPENAI].timeout == llm_router.ANSWER_SECONDS
    for client in clients.values():
        assert with_limit(client, 600).timeout == 600 and with_limit(client, None) is client
    assert reason(RuntimeError(" said ")) == "said" and reason(TimeoutError()) == "TimeoutError"
