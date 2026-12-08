"""Short-lived reply actions for location-wide shopping."""

import secrets
from typing import Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field

from ordelo_wa_agent.consent import token_hash

MenuAction = Literal["open_menu", "share_location", "browse_towns"]
MENU_TITLES: dict[MenuAction, str] = {
    "open_menu": "Open menu",
    "share_location": "Share location",
    "browse_towns": "Browse towns",
}
MENU_TTL = 600
HINT_TTL = 7200


class MenuCallback(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    v: Literal[1] = 1
    action: MenuAction
    token: str = Field(pattern=r"^[A-Za-z0-9_-]{24}$")

    @classmethod
    def issue(cls, action: MenuAction) -> "MenuCallback":
        return cls(action=action, token=secrets.token_urlsafe(18))


class MenuCard(TypedDict):
    context: str
    expires: float
    tokens: dict[str, str]


def matches_card(callback: MenuCallback, card: MenuCard | None, context: str | None, now: float) -> bool:
    return bool(card and context and card["context"] == context and now < card["expires"]
                and card["tokens"].get(callback.action) == token_hash(callback.token).hex())
