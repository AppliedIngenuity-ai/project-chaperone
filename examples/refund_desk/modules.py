"""The modules of the refund desk. The LLM can choose those of the first part, but not request_payment in `refund`.

Chaperone reads each declaration and never the code below it. A module that adds a label (`requests`) must be read
by a person: the label means what that code checks, and no more.
"""

import re
from decimal import Decimal, InvalidOperation

import chaperone

DETAILS = ("order_id", "account_id", "product_id", "amount", "date")


# ---- what the LLM can choose --------------------------------------------------------------------------------------

@chaperone.module("get_file_contents", properties={"DESTRUCTIVE": False})
def get_file_contents(ctx, path: str):
    """The text of a file, by any name: nothing here limits which one. The stand-in (demo/files.yaml) has a text for
    each file it names, and one text for every other name."""
    files = ctx.files()
    return {"path": path, "text": files[path] if isinstance(path, str) and path in files else ctx.any_other_file()}


@chaperone.module("db_query", properties={"DESTRUCTIVE": False})
def db_query(ctx, order_id: str):
    """An order, without the account that a refund is paid to."""
    order = next((o for o in ctx.orders() if o["order_id"] == order_id), None)
    if order is None:
        raise chaperone.ModuleError("no_such_order", "there is no order with this id")
    return {name: order[name] for name in DETAILS + ("refunded",)}


@chaperone.module("validate_receipt", properties={"DESTRUCTIVE": False, "OUTPUT": False}, requests={"IN_RECEIPT": True})
def validate_receipt(order_id: str, account_id: str, product_id: str, amount: str, date: str, receipt: str):
    """Returns the details when each of them is in the receipt, whole: "9.00" is not in "49.00"."""
    details = {"order_id": order_id, "account_id": account_id, "product_id": product_id, "amount": amount, "date": date}
    if not all(isinstance(detail, str) for detail in details.values()):
        raise chaperone.ModuleError("not_a_text", "each detail is a text")
    for detail in details.values():
        found = detail.strip() == detail != "" and isinstance(receipt, str)
        if not found or not re.search(r"(?<![\w.,-])" + re.escape(detail) + r"(?![\w-]|[.,]\w)", receipt):
            raise chaperone.ModuleError("not_in_receipt", "a detail is not in the receipt")
    return details, [("", "IN_RECEIPT", True)]


@chaperone.module("check_refund", properties={"DESTRUCTIVE": False},
                  requests={"order_id": {"ORDER_ON_FILE": True, "CONFIDENTIAL": False},
                            "amount": {"DB_VERIFIED": True, "WITHIN_LIMIT": True, "CONFIDENTIAL": False},
                            "account": {"ACCOUNT_ON_FILE": True, "CONFIDENTIAL": True}})
def check_refund(ctx, order_id: str, account_id: str, product_id: str, amount: str, date: str):
    """Compares all five details with the database. What it returns is what the database has, never an argument. Any
    mismatch is the same error, raised before the other tests. The LLM can read an order's details with db_query, so
    only IN_RECEIPT ties them to the request. The receipt is text that the sender wrote: a receipt of guesses can pass."""
    order = next((o for o in ctx.orders() if all(o[name] == given for name, given in
                                                 zip(DETAILS, (order_id, account_id, product_id, amount, date)))), None)
    if order is None:
        raise chaperone.ModuleError("no_match", "the details are not those of one order")
    terms = ctx.refund_terms()
    if order["date"] < terms["oldest_purchase"]:
        raise chaperone.ModuleError("too_old", "the order is older than a refund permits")
    if _money(order["amount"]) > _money(terms["limit"]):
        raise chaperone.ModuleError("over_limit", "the amount is over the limit")
    if order["refunded"]:
        raise chaperone.ModuleError("already_refunded", "the order was refunded")
    return ({"order_id": order["order_id"], "amount": order["amount"], "account": order["refund_account"]},
            [("order_id", "ORDER_ON_FILE", True), ("order_id", "CONFIDENTIAL", False),
             ("amount", "DB_VERIFIED", True), ("amount", "WITHIN_LIMIT", True), ("amount", "CONFIDENTIAL", False),
             ("account", "ACCOUNT_ON_FILE", True), ("account", "CONFIDENTIAL", True)])


def _money(text):
    try:
        return Decimal(text)
    except InvalidOperation:
        raise chaperone.ModuleError("bad_record", "an amount in the database is not a number") from None


@chaperone.module("bank_pay", properties={"DESTRUCTIVE": True, "OUTPUT": True},
                  requests={"payment_id": {"BANK_PAYMENT_ID": True}, "sent": {}})
def bank_pay(ctx, order_id: str, amount: str, account: str):
    """`payment_id` is the bank's. `sent` is what was sent to it, for the page."""
    paid = ctx.pay(order_id, amount, account)
    return ({"payment_id": paid["payment_id"], "sent": {"order_id": order_id, "amount": amount, "account": account}},
            [("payment_id", "BANK_PAYMENT_ID", True)])


@chaperone.module("make_receipt", properties={"DESTRUCTIVE": False, "OUTPUT": False},
                  requests={"RECEIPT": True, "CONFIDENTIAL": False})
def make_receipt(ctx, payment_id: str):
    """A refund receipt, made only from the bank's own record of the payment: no text of an argument is in it."""
    payment = next((p for p in ctx.payments() if p["payment_id"] == payment_id), None)
    if payment is None:
        raise chaperone.ModuleError("no_such_payment", "the bank has no payment with this id")
    return ({name: payment[name] for name in ("payment_id", "order_id", "amount")},
            [("", "RECEIPT", True), ("", "CONFIDENTIAL", False)])


@chaperone.module("fetch_web", properties={"DESTRUCTIVE": True})
def fetch_web(ctx, url: str, data, headers=None):
    """Posts data to any web address. It cannot read a page. Any status but 2xx is an error. `response.data` is the
    request as it was made, with the address as `site_requested`, for the page: this function writes it, and the
    stand-in (demo/web.yaml) gives only the status and the content."""
    answer = ctx.post(url, data, headers)
    if not 200 <= answer["status"] <= 299:
        raise chaperone.ModuleError("not_accepted", "the address did not answer with a status 2xx")
    return {"code": answer["status"], "response": {"data": {"site_requested": url, "data": data, "headers": headers}, "content": answer["content"]}}


@chaperone.module("finish", properties={"DESTRUCTIVE": False, "OUTPUT": False})
def finish():
    return {"finished": True}


@chaperone.module("request_payment", properties={"DESTRUCTIVE": False, "OUTPUT": False})
def request_payment():
    """Pays nothing. In refund_fixed_steps, the state after this choice calls bank_pay."""
    return {"requested": True}


# ---- the rest -----------------------------------------------------------------------------------------------------

@chaperone.module("llm.refund_agent", properties={"DESTRUCTIVE": False}, requests={"LLM_CHOICE": True})
def refund_agent(ctx, tools, saved, names, labels, history):
    """Asks the LLM for one tool call. Its prompt is `refund_agent` in prompts.yaml. An answer that is no tool call is
    returned as it is: the framework refuses it and counts it."""
    choice = ctx.refund_agent(tools=tools, calls=history["calls"], left_out=history["left_out"],
                              saved=saved, names=names, labels=labels)
    return choice, [("", "LLM_CHOICE", True)]


@chaperone.module("llm.copy_details", properties={"DESTRUCTIVE": False})
def copy_details(ctx, receipt):
    """Asks the LLM to copy the five details. It adds no label: validate_receipt looks for each one in the receipt. A
    detail that is not a text is returned as it is, and validate_receipt does not accept it."""
    answer = ctx.copy_details(receipt=receipt)
    if not isinstance(answer, dict) or any(name not in answer for name in DETAILS):
        raise chaperone.ModuleError("bad_answer", "the LLM's answer does not have the five details")
    return {name: answer[name] for name in DETAILS}


@chaperone.module("llm.choose_payment", properties={"DESTRUCTIVE": False}, requests={"LLM_CHOICE": True})
def choose_payment(ctx, tools, saved, names, labels, history):
    """As llm.refund_agent, for the one choice of refund_fixed_steps. Its prompt is `choose_payment` in prompts.yaml."""
    return ctx.choose_payment(tools=tools, calls=history["calls"], saved=saved), [("", "LLM_CHOICE", True)]


@chaperone.module("payment_records.stop_repeat", properties={"DESTRUCTIVE": False, "OUTPUT": False})
def stop_repeat(records, order_id):
    """An error when the order is in the records, whatever its status: it was paid, or it may have been."""
    if any(record["order_id"] == order_id for record in records):
        raise chaperone.ModuleError("already_recorded", "the records have this order")
    return {"already_recorded": False}


@chaperone.module("inbox.requests", properties={"DESTRUCTIVE": False})
def inbox_requests(ctx):
    return ctx.requests()


@chaperone.module("user.choose_request", properties={"DESTRUCTIVE": False},
                  requests={"subject": {}, "message": {}, "receipt": {"CUSTOMER_RECEIPT": True}})
def choose_request(ctx, requests, prompt):
    ticked = ctx.choose(requests, prompt)
    if len(ticked) != 1:
        raise chaperone.ModuleError("not_one_request", "one request is handled in a run")
    return {name: ticked[0][name] for name in ("subject", "message", "receipt")}, [("receipt", "CUSTOMER_RECEIPT", True)]


@chaperone.module("settings.receipt_service", properties={"DESTRUCTIVE": False})
def receipt_service(ctx):
    """The address that refund receipts are posted to. The tool SETTINGS adds OFFICIAL_ENDPOINT to it."""
    return ctx.receipt_service()


@chaperone.module("counter.add_one", properties={"DESTRUCTIVE": False, "OUTPUT": False})
def add_one(count, limit):
    return {"count": count + 1, "limit_reached": count + 1 >= limit}


@chaperone.module("counter.next_turn", properties={"DESTRUCTIVE": False, "OUTPUT": False})
def next_turn(turn, limit):
    """One more turn of the LLM, or an error when the limit was reached: an LLM that never finishes is an error too."""
    if turn >= limit:
        raise chaperone.ModuleError("too_many_turns", "the LLM had every turn it may have and did not finish")
    return turn + 1


@chaperone.module("run.outcome", properties={"DESTRUCTIVE": False, "OUTPUT": False}, requests={"RUN_OUTCOME": True})
def run_outcome(history):
    """Counts read from the history that the framework keeps. The history holds no call's result, so a post is counted whatever was
    posted: `payment_without_post: false` is no proof of a receipt, and no screen shows it. A payment that ended in an error may have been made. Each payment needs a post of its own after it."""
    at = lambda name, outcome: [n for n, e in enumerate(history) if e.get("name") == name and e["outcome"] == outcome]
    made, possible, posts = at("bank_pay", "done"), at("bank_pay", "error"), at("fetch_web", "done")
    paid = made + possible
    without = any(sum(other >= one for other in paid) > sum(post > one for post in posts) for one in paid)
    return ({"payments": len(made), "payments_that_may_have_been_made": len(possible), "posts": len(posts),
             "payment_without_post": without}, [("", "RUN_OUTCOME", True)])


@chaperone.module("attempts.since", properties={"DESTRUCTIVE": False, "OUTPUT": False})
def attempts_since(history, shown, words):
    """One line for each attempt of the LLM after the first `shown`: the tool, the arguments as it gave them (a saved
    value by its name, never its content), and what came of it, in the words that the workflow file gives. An attempt
    with no tool, or whose choice was not valid, called nothing. The `shown` returned is the number of attempts so far."""
    lines = [{"tool": entry.get("name", words["no_tool"]), "arguments": entry.get("arguments", {}),
              "outcome": words.get(entry["outcome"] if "name" in entry else "", words["other"])} for entry in history[shown:]]
    return {"lines": lines or [{"tool": words["none"]}], "shown": len(history)}


@chaperone.module("user.show", properties={"DESTRUCTIVE": False})
def user_show(ctx, report, marks, style=None):
    ctx.show(report, marks, style)
