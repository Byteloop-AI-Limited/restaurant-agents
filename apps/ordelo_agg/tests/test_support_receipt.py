"""The receipt a customer asks for again: send_receipt -> ordelo_wa_receipt_resend."""

from types import SimpleNamespace

from ordelo_wa_agent.graph import PROMPT, READ_ONLY_TOOLS, TURN_ENDING_TOOLS
from ordelo_wa_agent.progress import PRINT_BUTTON, RECEIPT_BUTTON, render_receipt
from ordelo_wa_agent.support_tools import CARD_BODY_MAX, resend_receipt

from test_app import PHONE, call, deliver
from test_conversation import ORDER, ClaimDb
from test_support_instructions import chat, result_of

OTHER = "SFCS-WXYZ-99"
PAID = {
    "result": "ok", "order_number": ORDER, "restaurant": "The Chai Place", "mode": "delivery", "kind": "full",
    "state": "delivered", "town": "orpington", "authorised_at": "2026-12-21T19:02:00+00:00",
    "payment_state": "captured", "paid_at": "2026-12-21T19:14:20+00:00",
    "items": [{"product_name": "Choley Bhatura", "quantity": 4, "price": 7.99, "modifications": []}],
    "service_charge": 2, "delivery_fee": 1.49, "small_order_fee": 0, "final_order_value": 35.45,
}


class ReceiptDb(ClaimDb):
    def __init__(self, data=PAID, error=None):
        super().__init__()
        self.data, self.error = data, error

    def rpc(self, name, args):
        if name != "ordelo_wa_receipt_resend":
            return super().rpc(name, args)
        self.requests.append((name, args))
        if self.error:
            raise self.error
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=self.data))

    @property
    def asked(self):
        return [args for name, args in self.requests if name == "ordelo_wa_receipt_resend"]


class Wa:
    def __init__(self, error=None):
        self.sent, self.error = [], error

    async def send_message(self, **kwargs):
        self.sent.append(kwargs)
        if self.error:
            raise self.error


async def resend(data=PAID, *, order=None, default=ORDER, page="https://ordelo.app/town/orpington/orders/x", wa=None):
    wa = wa or Wa()

    async def rpc(name, **kwargs):
        return data

    async def order_page_url(claim):
        return page

    async def order_finder():
        return "https://ordelo.app/orders/find"

    out = await resend_receipt(SimpleNamespace(rpc=rpc, order_page_url=order_page_url),
                               SimpleNamespace(order_finder=order_finder), PHONE, order, default_order=default, wa=wa)
    return out, wa.sent


def test_a_charged_receipt_says_amount_paid_and_the_date():
    text = render_receipt(PAID)
    assert "Choley Bhatura" in text and "Service charge: £2.00" in text and "Delivery fee: £1.49" in text
    assert "Amount paid: £35.45" in text and "Date paid: 21 December 2026 at 19:14" in text
    assert "hold" not in text


def test_a_held_payment_is_never_called_paid_and_the_automatic_receipt_is_unchanged():
    held = {**PAID, "payment_state": "authorised", "paid_at": None}
    automatic = {k: v for k, v in PAID.items() if k not in {"payment_state", "paid_at"}}
    for receipt in (held, automatic):
        text = render_receipt(receipt)
        assert "Payment received (hold placed): £35.45" in text and "Amount paid" not in text and "Date paid" not in text


async def test_the_model_sends_the_receipt_then_writes_its_own_line():
    db = ReceiptDb()
    c = await chat(call("send_receipt"), call("send_options", text="Here's your receipt."), db=db)
    await deliver(c.app, c.wa, "can I have a receipt please")
    assert db.asked == [{"p_sender": PHONE, "p_order_number": ORDER}]
    assert result_of(c.model) == {"result": "sent", "order_number": ORDER, "itemised": True}


async def test_an_order_outside_this_thread_is_left_to_sql():
    db = ReceiptDb({"result": "no_access"})
    c = await chat(call("send_receipt", order_number=f" {OTHER.lower()} "), call("send_options", text="ok"), db=db)
    await deliver(c.app, c.wa, "receipt for my last order")
    assert db.asked == [{"p_sender": PHONE, "p_order_number": OTHER}]
    assert result_of(c.model) == {"result": "no_access", "order_number": OTHER}


async def test_the_card_opens_the_order_page_or_the_finder():
    for page, url in (("https://ordelo.app/p", "https://ordelo.app/p#receipt"), (None, "https://ordelo.app/orders/find")):
        out, sent = await resend(page=page)
        assert out["result"] == "sent" and len(sent) == 1
        assert (sent[0]["buttons"].title, sent[0]["buttons"].url) == (RECEIPT_BUTTON, url)
        assert "Amount paid: £35.45" in sent[0]["text"]


async def test_the_card_says_how_to_print_from_the_order_page():
    held = {**PAID, "payment_state": "authorised", "paid_at": None}
    for data, section in ((PAID, "Receipt"), ({**PAID, "payment_state": "refunded"}, "Receipt"), (held, "Order summary")):
        _, sent = await resend(data)
        assert sent[0]["text"].endswith(
            f"tap *{RECEIPT_BUTTON}*, then tap *{PRINT_BUTTON}* in the {section} section.")
    _, sent = await resend(page=None)  # the order finder has no print button
    assert PRINT_BUTTON not in sent[0]["text"]
    assert PRINT_BUTTON not in render_receipt(PAID)  # so the automatic receipt is unchanged


async def test_a_receipt_too_long_for_a_card_goes_out_as_text():
    items = [{"product_name": f"Dish number {n} with a long name", "quantity": 1, "price": 1, "modifications": []}
             for n in range(60)]
    out, sent = await resend({**PAID, "items": items})
    assert out["result"] == "sent" and len(sent[0]["text"]) > CARD_BODY_MAX
    assert "buttons" not in sent[0] and sent[0]["text"].endswith("/orders/x#receipt")
    assert "open the link below" in sent[0]["text"] and RECEIPT_BUTTON not in sent[0]["text"]


async def test_a_summary_chat_gets_no_prices():
    out, sent = await resend({k: PAID[k] for k in ("result", "order_number", "restaurant", "mode", "state", "town",
                                                   "payment_state", "paid_at")} | {"kind": "summary"})
    assert out == {"result": "sent", "order_number": ORDER, "itemised": False}
    assert "£" not in sent[0]["text"]


async def test_every_other_result_sends_nothing():
    for data, expected in (
        ({"result": "choose", "order_numbers": [ORDER, OTHER]}, {"result": "choose", "order_numbers": [ORDER, OTHER]}),
        ({"result": "not_charged", "order_number": ORDER}, {"result": "not_charged", "order_number": ORDER}),
        ({"result": "surprise"}, {"result": "error"}), (None, {"result": "error"}),
    ):
        assert await resend(data) == (expected, [])


async def test_failures_are_reported_and_not_repeated():
    out, sent = await resend(wa=Wa(error=RuntimeError("provider")))
    assert out == {"result": "error"} and len(sent) == 1
    c = await chat(call("send_receipt"), call("send_options", text="sorry"), db=ReceiptDb(error=RuntimeError("db")))
    await deliver(c.app, c.wa, "receipt")
    assert result_of(c.model) == {"result": "error"}


def test_the_tool_is_mutating_and_the_prompt_explains_it():
    assert "send_receipt" not in READ_ONLY_TOOLS | TURN_ENDING_TOOLS
    for needle in ("call send_receipt once", "View receipt button", PRINT_BUTTON,
                   "not_charged: say the card was not", "not a VAT invoice"):
        assert needle in PROMPT, needle
