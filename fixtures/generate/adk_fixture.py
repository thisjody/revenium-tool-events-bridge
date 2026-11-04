"""Real Google ADK spans with a stub model (no API key, no network).

Scenarios, one trace each:
  parallel   one model turn asks for three tools at once
  fanout     a ParallelAgent runs two sub-agents, each with its own tool;
             one tool raises
  agenttool  an agent calls another agent as a tool (AgentTool); the inner
             agent's model call and tool run sit under the outer tool span
"""

import asyncio
import os
from typing import AsyncGenerator, Dict, List

os.environ.setdefault("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "true")
os.environ.setdefault("ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS", "true")

import _otel  # noqa: E402

provider = _otel.setup("adk-fixture")

from google.adk.agents import LlmAgent, ParallelAgent  # noqa: E402
from google.adk.models.base_llm import BaseLlm  # noqa: E402
from google.adk.models.llm_request import LlmRequest  # noqa: E402
from google.adk.models.llm_response import LlmResponse  # noqa: E402
from google.adk.runners import InMemoryRunner  # noqa: E402
from google.adk.tools.agent_tool import AgentTool  # noqa: E402
from google.genai import types  # noqa: E402


class StubLlm(BaseLlm):
    """Asks for the scripted tool calls on the first turn, then answers."""

    calls: List[Dict] = []

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        last = llm_request.contents[-1] if llm_request.contents else None
        answered = bool(last and any(p.function_response for p in (last.parts or [])))
        usage = types.GenerateContentResponseUsageMetadata(
            prompt_token_count=40, candidates_token_count=8, total_token_count=48
        )
        if answered or not self.calls:
            yield LlmResponse(
                content=types.Content(role="model", parts=[types.Part(text="done")]),
                usage_metadata=usage,
            )
            return
        parts = [types.Part.from_function_call(name=c["name"], args=c["args"]) for c in self.calls]
        yield LlmResponse(content=types.Content(role="model", parts=parts), usage_metadata=usage)


def get_weather(city: str) -> dict:
    return {"city": city, "forecast": "fog"}


def get_time(city: str) -> dict:
    return {"city": city, "time": "09:00"}


def lookup_account(account: str, api_key: str) -> dict:
    return {"account": account, "balance": 12, "note": _otel.CANARY_ARG}


def search_flights(origin: str) -> dict:
    return {"origin": origin, "flights": 3}


def search_hotels(city: str) -> dict:
    raise ValueError(_otel.CANARY_EXC)


def reserve_table(restaurant: str) -> dict:
    return {"restaurant": restaurant, "confirmed": True}


def stub(name, calls):
    return StubLlm(model=f"stub-{name}", calls=calls)


def parallel_agent() -> LlmAgent:
    return LlmAgent(
        name="weather_agent",
        model=stub("weather", [
            {"name": "get_weather", "args": {"city": "San Francisco"}},
            {"name": "get_time", "args": {"city": "San Francisco"}},
            {"name": "lookup_account", "args": {"account": _otel.CANARY_ARG, "api_key": _otel.CANARY_API_KEY}},
        ]),
        tools=[get_weather, get_time, lookup_account],
    )


def fanout_agent() -> ParallelAgent:
    flights = LlmAgent(
        name="flights_agent",
        model=stub("flights", [{"name": "search_flights", "args": {"origin": "SFO"}}]),
        tools=[search_flights],
    )
    hotels = LlmAgent(
        name="hotels_agent",
        model=stub("hotels", [{"name": "search_hotels", "args": {"city": "Lisbon"}}]),
        tools=[search_hotels],
    )
    return ParallelAgent(name="trip_fanout", sub_agents=[flights, hotels])


def agenttool_agent() -> LlmAgent:
    booking = LlmAgent(
        name="booking_agent",
        description="books tables",
        model=stub("booking", [{"name": "reserve_table", "args": {"restaurant": "Zuni"}}]),
        tools=[reserve_table],
    )
    return LlmAgent(
        name="concierge",
        model=stub("concierge", [{"name": "booking_agent", "args": {"request": "table for two at Zuni"}}]),
        tools=[AgentTool(agent=booking)],
    )


async def run(agent, prompt: str) -> None:
    runner = InMemoryRunner(agent=agent, app_name="fixture")
    session = await runner.session_service.create_session(app_name="fixture", user_id="u1")
    msg = types.Content(role="user", parts=[types.Part(text=prompt)])
    async for _ in runner.run_async(user_id="u1", session_id=session.id, new_message=msg):
        pass


async def main() -> None:
    scenarios = [
        (parallel_agent(), f"weather and my balance; my key is {_otel.CANARY_API_KEY}"),
        (fanout_agent(), "plan a trip"),
        (agenttool_agent(), "book dinner"),
    ]
    for agent, prompt in scenarios:
        try:
            await run(agent, prompt)
        except Exception as e:  # a failing tool ends the run; its spans are already recorded
            print(f"{agent.name}: run ended with {type(e).__name__}")


if __name__ == "__main__":
    asyncio.run(main())
    provider.force_flush()
    provider.shutdown()
