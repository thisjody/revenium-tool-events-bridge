"""Real Strands Agents spans with a stub model (no API key, no network).

Scenarios, one trace each:
  parallel   one model turn asks for two tools at once (Strands runs them
             concurrently); one tool raises
  subagent   an agent calls a tool that runs a second agent with its own tool
"""

import json
import os

os.environ.setdefault("OTEL_SEMCONV_STABILITY_OPT_IN", "gen_ai_latest_experimental")

import _otel  # noqa: E402

provider = _otel.setup("strands-fixture")

from strands import Agent, tool  # noqa: E402
from strands.models.model import Model  # noqa: E402


class StubModel(Model):
    """Streams the scripted tool calls on the first turn, then a final answer."""

    def __init__(self, calls):
        self.calls = calls
        self.config = {"model_id": "stub-model"}

    def update_config(self, **cfg):
        self.config.update(cfg)

    def get_config(self):
        return self.config

    async def structured_output(self, output_model, prompt, system_prompt=None, **kwargs):
        raise NotImplementedError
        yield  # pragma: no cover

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):
        last = messages[-1] if messages else {}
        answered = any("toolResult" in block for block in last.get("content", []))
        yield {"messageStart": {"role": "assistant"}}
        if answered or not self.calls:
            yield {"contentBlockDelta": {"delta": {"text": "done"}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "end_turn"}}
        else:
            for i, call in enumerate(self.calls):
                yield {"contentBlockStart": {"start": {"toolUse": {"toolUseId": f"tooluse_{call['name']}_{i}", "name": call["name"]}}}}
                yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(call["args"])}}}}
                yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "tool_use"}}
        yield {"metadata": {"usage": {"inputTokens": 40, "outputTokens": 8, "totalTokens": 48}, "metrics": {"latencyMs": 1}}}


@tool
def fetch_invoice(invoice_id: str, api_key: str) -> dict:
    """Fetch an invoice."""
    return {"invoice": invoice_id, "amount": 42, "note": _otel.CANARY_ARG}


@tool
def charge_card(card_token: str) -> dict:
    """Charge a card."""
    raise RuntimeError(_otel.CANARY_EXC)


@tool
def web_lookup(query: str) -> str:
    """Look something up."""
    return f"results for {query}"


@tool
def ask_researcher(question: str) -> str:
    """Ask the research agent."""
    researcher = Agent(
        name="researcher",
        model=StubModel([{"name": "web_lookup", "args": {"query": question}}]),
        tools=[web_lookup],
        callback_handler=None,
    )
    return str(researcher(question))


def main() -> None:
    billing = Agent(
        name="billing_agent",
        model=StubModel([
            {"name": "fetch_invoice", "args": {"invoice_id": "INV-9", "api_key": _otel.CANARY_API_KEY}},
            {"name": "charge_card", "args": {"card_token": _otel.CANARY_ARG}},
        ]),
        tools=[fetch_invoice, charge_card],
        callback_handler=None,
    )
    try:
        billing(f"settle invoice INV-9 with key {_otel.CANARY_API_KEY}")
    except Exception as e:
        print(f"billing_agent: run ended with {type(e).__name__}")

    planner = Agent(
        name="planner",
        model=StubModel([{"name": "ask_researcher", "args": {"question": "surf forecast ocean beach"}}]),
        tools=[ask_researcher],
        callback_handler=None,
    )
    planner("what is the surf like")


if __name__ == "__main__":
    main()
    provider.force_flush()
    provider.shutdown()
