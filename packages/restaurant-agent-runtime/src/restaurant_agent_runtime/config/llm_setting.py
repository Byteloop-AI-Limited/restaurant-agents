"""LLM settings model constructed at the application composition root."""

# %%
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field
from langchain_openai import ChatOpenAI


class LLMSettings(BaseSettings):
    model: str = Field(..., alias="llm_model")
    openai_api_key: str = Field(..., alias="llm_openai_api_key")
    model_config = SettingsConfigDict(extra="allow")

    # def _build_client(self, *, parallel_tool_calls: bool | None = None) -> ChatOpenAI:
    #     model_kwargs = {}
    #     if parallel_tool_calls is not None:
    #         model_kwargs["parallel_tool_calls"] = parallel_tool_calls
    #     return ChatOpenAI(
    #         model="gpt-6-luna",
    #         openai_api_key=self.openai_api_key,
    #         # Luna requires reasoning_effort="none" for Chat Completions tool calls.
    #         reasoning_effort="none",
    #         use_responses_api=False,
    #         max_tokens=None,
    #         timeout=None,
    #         max_retries=2,
    #         model_kwargs=model_kwargs,
    #     )

    # Original builder using the configured llm_model.
    def _build_client(self, *, parallel_tool_calls: bool | None = None) -> ChatOpenAI:
        model_kwargs = {}
        if parallel_tool_calls is not None:
            model_kwargs["parallel_tool_calls"] = parallel_tool_calls
        return ChatOpenAI(
            model=self.model,
            openai_api_key=self.openai_api_key,
            temperature=0,
            max_tokens=None,
            timeout=None,
            max_retries=2,
            model_kwargs=model_kwargs,
        )

    @property
    def llm_client(self):
        """Return a ChatOpenAI client using the configured API key."""
        return self._build_client()

    @property
    def llm_client_single_tool_turn(self):
        """Return a client that disables parallel tool calls.

        The WhatsApp agents rely on middleware that appends AI messages after tool
        execution, so they must keep tool-calling to one tool per assistant turn.
        """
        return self._build_client(parallel_tool_calls=False)
