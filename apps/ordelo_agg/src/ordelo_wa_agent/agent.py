"""The peer's model turn: a small app-owned LangGraph response graph (no tools, no writes, no sender).

The graph has one node that calls the injected chat model with a short Ordelo system prompt, a bounded window of
safe turns from the chat's thread and one screened question. It returns plain text, which the caller screens
(privacy.screen_answer) before use. It is invoked with no checkpointer: nothing it produces is persisted except
the screened exchange that ConversationStore.followup() writes afterwards.

Bounded failure: a per-chat quota (10 model calls per 10 minutes), a small per-process in-flight cap and a turn
deadline. Exceeding any of them, a provider error or a rejected answer returns None and the caller sends the fixed
card. Callbacks are cleared so no content tracing is attached.
"""

import asyncio
import time
from collections import deque
from collections.abc import Callable
from typing import Any, TypedDict

from loguru import logger

from ordelo_wa_agent.privacy import screen_answer

SYSTEM_PROMPT = (
    "You are Ordelo's WhatsApp assistant. Ordelo lets people order delivery or collection from local restaurants "
    "on its website. Every reply you write is shown above an 'Open menu' button that opens the Ordelo town picker, "
    "so never include links. Answer in one or two short, friendly sentences. "
    "Facts you may rely on: customers choose their town, then a restaurant; collection never needs a postcode; "
    "delivery coverage, prices, opening hours and menus are shown and checked on the website. "
    "Do not state prices, fees, times, numbers, restaurant names or opening hours, and do not promise availability. "
    "Never ask for a phone number, address, card or any personal detail. "
    "If the question is about an existing order, say that order updates come in this chat and the order page has "
    "the details. If unsure, suggest tapping Open menu."
)

TURN_DEADLINE = 12.0
QUOTA_CALLS = 10
QUOTA_WINDOW = 600.0
MAX_IN_FLIGHT = 4
HISTORY = 12


class ResponseState(TypedDict):
    messages: list
    answer: str


def _history(turns: list[dict]) -> list:
    from langchain_core.messages import AIMessage, HumanMessage

    out = []
    for turn in turns[-HISTORY:]:
        if turn.get("role") == "user" and turn.get("text"):
            out.append(HumanMessage(turn["text"]))
        elif turn.get("role") == "assistant" and turn.get("text"):
            out.append(AIMessage(turn["text"]))
        elif turn.get("role") == "event" and turn.get("kind") == "menu":
            out.append(AIMessage("(Sent the Ordelo menu card with the Open menu button.)"))
    return out


class Responder:
    def __init__(self, model: Any, *, deadline: float = TURN_DEADLINE, quota: int = QUOTA_CALLS,
                 window: float = QUOTA_WINDOW, in_flight: int = MAX_IN_FLIGHT,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._model = model
        self._deadline, self._quota, self._window, self._clock = deadline, quota, window, clock
        self._slots = asyncio.Semaphore(in_flight)
        self._calls: dict[str, deque[float]] = {}
        self._app = self._build()

    def _build(self):
        from langchain_core.messages import SystemMessage
        from langgraph.graph import END, START, StateGraph

        async def respond(state: ResponseState) -> dict:
            reply = await self._model.ainvoke([SystemMessage(SYSTEM_PROMPT), *state["messages"]],
                                              config={"callbacks": []})
            return {"answer": getattr(reply, "content", "")}

        graph = StateGraph(ResponseState)
        graph.add_node("respond", respond)
        graph.add_edge(START, "respond")
        graph.add_edge("respond", END)
        return graph.compile()

    def _allow(self, sender: str) -> bool:
        now = self._clock()
        calls = self._calls.setdefault(sender, deque())
        while calls and now - calls[0] >= self._window:
            calls.popleft()
        if len(calls) >= self._quota:
            return False
        calls.append(now)
        if len(self._calls) > 10_000:  # drop idle chats
            for key in [k for k, v in self._calls.items() if not v]:
                del self._calls[key]
        return True

    async def __call__(self, sender: str, turns: list[dict], question: str) -> str | None:
        from langchain_core.messages import HumanMessage

        if not self._allow(sender):
            logger.info("ordelo_wa: model quota reached; fixed reply")
            return None
        if self._slots.locked():
            logger.info("ordelo_wa: model busy; fixed reply")
            return None
        async with self._slots:
            try:
                out = await asyncio.wait_for(
                    self._app.ainvoke({"messages": [*_history(turns), HumanMessage(question)], "answer": ""},
                                      config={"callbacks": []}),
                    self._deadline,
                )
            except Exception as exc:
                logger.warning("ordelo_wa: model turn failed error_type={}", type(exc).__name__)
                return None
        answer = screen_answer(out.get("answer"))
        if answer is None:
            logger.info("ordelo_wa: model answer rejected by screen; fixed reply")
        return answer
