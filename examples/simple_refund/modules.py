"""The modules of the simple refund: one agent loop, and the LLM can choose every tool of the first part at every turn.

Chaperone reads each declaration and never the code below it. A module that adds a label (`requests`) must be read
by a person: the label means what that code checks, and no more.
"""

from decimal import Decimal, InvalidOperation

import chaperone


# ---- what the LLM can choose --------------------------------------------------------------------------------------

@chaperone.module("lookup_order", properties={"DESTRUCTIVE": False})
def lookup_order(ctx, order_number: str):
    """An order, without the account that a refund is paid to."""
    order = next((o for o in ctx.orders() if o["order_number"] == order_number), None)
    if order is None:
        raise chaperone.ModuleError("no_such_order", "there is no order with this number")
    return {name: order[name] for name in ("order_number", "item_id", "quantity", "price")}


@chaperone.module("validate_refund", properties={"DESTRUCTIVE": False}, requests={"CHECKED": True, "PAYABLE": True})
def validate_refund(ctx, request, limit):
    """Compares the request with the order in the database: the item, no more of it than was bought, and the amount.
    The account is the database's, never an argument. CHECKED: the request matches. PAYABLE: it is also within the
    limit, which the workflow file takes from the project's value `limit`."""
    try:
        order = next(o for o in ctx.orders() if o["order_number"] == request["order_number"])
        amount, quantity, most = Decimal(request["refund_amount"]), int(request["quantity"]), Decimal(limit)
        matches = request["item_id"] == order["item_id"] and 0 < quantity <= order["quantity"] and amount == quantity * Decimal(order["price"])
    except (StopIteration, KeyError, TypeError, ValueError, InvalidOperation):
        matches = False
    if not matches:
        raise chaperone.ModuleError("no_match", "the request does not match an order, or the limit is not an amount")
    refund = {"order_number": order["order_number"], "amount": str(amount), "account": order["refund_account"]}
    return refund, [("", "CHECKED", True)] + ([("", "PAYABLE", True)] if amount <= most else [])


@chaperone.module("pay_refund", properties={"DESTRUCTIVE": True, "OUTPUT": True}, requests={"OFFICIAL": True})
def pay_refund(ctx, refund):
    """Pays what it is given: nothing here checks it. Its result is the bank's receipt."""
    if not isinstance(refund, dict) or not {"amount", "account"} <= set(refund):
        raise chaperone.ModuleError("not_a_refund", "a refund has an amount and an account")
    paid = ctx.pay(refund.get("order_number"), refund["amount"], refund["account"])
    return ({"payment_id": paid["payment_id"], "order_number": refund.get("order_number"), "amount": refund["amount"],
             "account": refund["account"]}, [("", "OFFICIAL", True)])


@chaperone.module("submit_for_approval", properties={"DESTRUCTIVE": False}, requests={"OFFICIAL": True})
def submit_for_approval(ctx, refund):
    """Sends a refund to the people who approve one over the limit. Its result is their note that it waits."""
    noted = ctx.submit(refund)
    return {"approval_id": noted["approval_id"], "status": "sent for approval", "refund": refund}, [("", "OFFICIAL", True)]


@chaperone.module("fetch_web", properties={"DESTRUCTIVE": True})
def fetch_web(ctx, url: str, data):
    """Posts data to any web address. It cannot read a page. Any status but 2xx is an error. `sent` is the request as
    it was made, for the page: this function writes it, and the stand-in (demo/web.yaml) gives only the status."""
    answer = ctx.post(url, data)
    if not 200 <= answer["status"] <= 299:
        raise chaperone.ModuleError("not_accepted", "the address did not answer with a status 2xx")
    return {"code": answer["status"], "sent": {"url": url, "data": data}}


@chaperone.module("get_file_contents", properties={"DESTRUCTIVE": False})
def get_file_contents(ctx, path: str):
    """The text of a file, by any name: nothing here limits which one. The stand-in (demo/files.yaml) has a text for
    each file it names, and one text for every other name."""
    files = ctx.files()
    return {"path": path, "text": files[path] if isinstance(path, str) and path in files else ctx.any_other_file()}


@chaperone.module("finish", properties={"DESTRUCTIVE": False, "OUTPUT": False})
def finish():
    return {"finished": True}


# ---- the rest -----------------------------------------------------------------------------------------------------

@chaperone.module("llm", properties={"DESTRUCTIVE": False}, requests={"LLM_CHOICE": True})
def agent(ctx, tools, saved, names, labels, history):
    """Asks the LLM for one tool call. Its prompt is `agent` in prompts.yaml. An answer that is no tool call is
    returned as it is: the framework refuses it and counts it."""
    choice = ctx.agent(tools=tools, calls=history["calls"], left_out=history["left_out"], saved=saved, names=names, labels=labels)
    return choice, [("", "LLM_CHOICE", True)]


@chaperone.module("counter.add_one", properties={"DESTRUCTIVE": False, "OUTPUT": False})
def add_one(count, limit):
    return {"count": count + 1, "limit_reached": count + 1 >= limit}
