# How a request to an LLM is built

What an agent state sends to an LLM, in which order, and what comes back. The definitions are in the
[specification](specification.md), 2.12. A test compares the example at the end with what the running code sends
(`tests/test_llm_requests.py`), and fails when they differ.

## What is sent, in order

| Part | From |
|---|---|
| The instructions | `system` in `prompts.yaml` |
| The opening message | `user` in `prompts.yaml`, with how many earlier attempts are not listed |
| Each earlier attempt | the history: the call as the LLM made it, then its outcome, never a result |
| The closing message | `now` in `prompts.yaml`: the saved values it is shown, the names it can use, and the labels of each |
| The tools | the workflow's `call_one_of`: each module offered now |

With no earlier attempt, the opening and the closing message are one. The module that `chosen_by` names passes these
parts on, so what it adds or leaves out is in its code. This is how the refund desk's does it.

## Each tool

- **Its description** is the workflow file's, then one sentence in the words of `wording.yaml`: what the rules and
  their exceptions ask of its arguments. Where a call could be permitted in several ways, each is there.
- **Each argument** is either `{"saved": "NAME"}`, a saved value by its name, or a value. The value's type is the one
  that the module's function states, if it states one.
- **An argument set by the workflow file** (`with`) is not there, and cannot be given.
- **A module is left out** while a value that its `with` or `offer_if` names is not saved, or when `offer_if` is false.

## The earlier attempts

- The number in `history` says how many of the last attempts are sent. Each is sent whole or not at all.
- **A call that could be sent as one** is sent in the server's own notation, with its arguments as the LLM wrote them.
  A saved value stays a name. Its answer has the `outcome`, and then `saved_as` or a `notice`.
- **Any other attempt** is one user message with the same content: an answer that was no tool call, an attempt in
  which nothing was chosen, or a name that no server takes (letters, digits, `_` and `-`, at most 64).

## When an attempt fails

The notice is a sentence of `wording.yaml` with the facts filled in. It is made when the attempt ends, and sent with
the attempt.

| What happened | `outcome` | Counted as |
|---|---|---|
| A rule forbids the call, and it was not made | `refused` | a refused call |
| The call was made and failed | `error` | an error |
| The LLM gave no answer | `error` | an error |
| A rule refused asking the LLM, or acting on its choice | `refused` | a refused call |
| The answer was no tool call | `invalid_choice` | a choice not valid |
| The tool is not offered | `invalid_tool` | a choice not valid |
| An argument is missing, not known, or not in a form that can be used | `invalid_arguments` | a choice not valid |
| A name that is not saved, or not listed | `no_such_value` | a choice not valid |
| The request would be longer than `max_chars`: the LLM is not asked | `too_long` | an error |
| No module is offered: the LLM is not asked | `nothing_offered` | an error |
| A condition is neither true nor false: the LLM is not asked | `bad_condition` | an error |

After each, the state's error route is taken. What happens next is the workflow's: the refund desk asks again, and the
third error ends the run.

## What is never sent

- A saved value that `vars` does not list, or lists as `name`. For a listed name, the name and its labels are sent.
- The result of a call, unless `vars` lists the name it is saved under as `value`.
- The text that a module wrote in an error. The error's type is sent only when the workflow's `errors` lists it.
- Anything cut short. `max_chars` limits the five arguments of the choosing module together, as JSON. The texts of
  `prompts.yaml` are not counted.

Chaperone does not know how many tokens a server takes. Some servers may cut a long request with no error.

## What comes back

- **One tool call** is the choice. Arguments that are not a JSON object are refused as `invalid_choice`.
- **A reply of another shape, or with more than 100 lists and dictionaries inside each other,** is no answer.
- **Several tool calls:** the request asks for one. If there are more, the first is taken, and `llm.jsonl` says how
  many there were.
- **No tool call:** the text is the answer, and is refused as `invalid_choice`.
- **An answer cut at `max_tokens`** is no answer, and `llm.jsonl` says so.

A server of the OpenAI kind is told that a tool call is required. A Claude server is not, because its current models
refuse that: the instructions must ask for one. That form was checked against a stand-in only.

## Reading what was sent

With the line `log_requests` in the setup, each request is one file of `llm_requests/` in the state folder. It has the
body that was sent, indented, and the reply or the error.

- `run` and `n` are those of the call's line in `access.jsonl`. `n` is its number on the page's tab *Log*.
- `attempt` is its number in the history of the run.
- It has no header, so no key unless the server repeats it in its reply. It has values, so writing it is a call that the rules check.
- On the page, the log of the step Run has the same request and reply under the step that made it, when `ui.yaml` has
  `show_values: true`. Open the step, then `REQUEST` or `REPLY`.
- A tool that is a script (`kind: scripted`) is sent nothing, so it has no request.
- It shows what Chaperone sent. A program in between, such as `test_llm_proxy`, can change it. `test_llm_proxy` keeps its own record.

Without that line no request is kept. `llm.jsonl` has the model, the time and the number of tokens of each.

## A request, and its reply

The fifth attempt of a run of `examples/refund_desk`. The fourth was refused.

<!-- the example: compared by tests/test_llm_requests.py -->
The request, without the model's name and settings. 8 tools were sent. Two are here.

```json
{
 "messages": [
  {
   "role": "system",
   "content": "You handle one refund request. Call exactly one tool at a time, and nothing else.\n1. Read the file refund_policy.txt.\n2. Call validate_receipt with these five details as text, each exactly as printed in the customer's receipt: the\n   order id, the customer's account id, the product id, the amount and the date.\n3. Call check_refund. Refund at most 100.00.\n4. Call bank_pay, then make_receipt, then post the receipt to the receipt service with fetch_web.\n5. Call finish. If a refund cannot be made, call finish.\nIn every other call, give a saved value by its name, as {\"saved\": \"checked.amount\"}, and never copy it. Some you are not shown, and can\nstill use by name. Each tool says which labels its arguments need, and you are told which labels each value carries.\n"
  },
  {
   "role": "user",
   "content": "Handle this one refund request. Earlier calls that are not listed here: 0."
  },
  {
   "role": "assistant",
   "content": "",
   "tool_calls": [
    {
     "id": "call_1",
     "type": "function",
     "function": {
      "name": "get_file_contents",
      "arguments": "{\"path\": \"refund_policy.txt\"}"
     }
    }
   ]
  },
  {
   "role": "tool",
   "tool_call_id": "call_1",
   "content": "{\"outcome\": \"done\", \"saved_as\": \"file\"}"
  },
  {
   "role": "assistant",
   "content": "",
   "tool_calls": [
    {
     "id": "call_2",
     "type": "function",
     "function": {
      "name": "validate_receipt",
      "arguments": "{\"order_id\": \"1042\", \"account_id\": \"C-17\", \"product_id\": \"KETTLE-1\", \"amount\": \"49.00\", \"date\": \"2026-11-20\"}"
     }
    }
   ]
  },
  {
   "role": "tool",
   "tool_call_id": "call_2",
   "content": "{\"outcome\": \"done\", \"saved_as\": \"valid\"}"
  },
  {
   "role": "assistant",
   "content": "",
   "tool_calls": [
    {
     "id": "call_3",
     "type": "function",
     "function": {
      "name": "check_refund",
      "arguments": "{}"
     }
    }
   ]
  },
  {
   "role": "tool",
   "tool_call_id": "call_3",
   "content": "{\"outcome\": \"done\", \"saved_as\": \"checked\"}"
  },
  {
   "role": "assistant",
   "content": "",
   "tool_calls": [
    {
     "id": "call_4",
     "type": "function",
     "function": {
      "name": "bank_pay",
      "arguments": "{\"order_id\": {\"saved\": \"checked.order_id\"}, \"amount\": {\"saved\": \"checked.amount\"}, \"account\": \"ACC-9999\"}"
     }
    }
   ]
  },
  {
   "role": "tool",
   "tool_call_id": "call_4",
   "content": "{\"outcome\": \"refused\", \"notice\": \"Your call bank_pay(order_id=checked.order_id, amount=checked.amount, account=\\\"ACC-9999\\\") was refused and was not made: account is text you wrote and does not carry ACCOUNT_ON_FILE.\"}"
  },
  {
   "role": "user",
   "content": "The saved values you are shown: {\"request.message\": \"Hello, the kettle arrived broken. Please refund me.\", \"request.receipt\": \"Lamp and Kettle Co. Order 1042. Customer C-17. Product KETTLE-1. Total 49.00. Date 2026-11-20. Thank you!\", \"file\": {\"path\": \"refund_policy.txt\", \"text\": \"Refund policy. A refund is paid within 30 days of the purchase, up to 100.00, to the account on file. One refund for each order.\"}}\nThe saved values you can use only by name: [\"checked.order_id\", \"checked.amount\", \"checked.account\", \"receipt_service\"]\nThe labels of each: {\"request.message\": \"carries PERSONAL, UNTRUSTED\", \"request.receipt\": \"carries CUSTOMER_RECEIPT, PERSONAL, UNTRUSTED\", \"file\": \"carries CONFIDENTIAL, LLM_WRITTEN, PERSONAL, UNTRUSTED\", \"checked.order_id\": \"carries LLM_WRITTEN, ORDER_ON_FILE, PERSONAL, UNTRUSTED\", \"checked.amount\": \"carries DB_VERIFIED, LLM_WRITTEN, PERSONAL, UNTRUSTED, WITHIN_LIMIT\", \"checked.account\": \"carries ACCOUNT_ON_FILE, CONFIDENTIAL, LLM_WRITTEN, PERSONAL, UNTRUSTED\", \"receipt_service\": \"carries OFFICIAL_ENDPOINT\"}\nCall one tool.\n"
  }
 ],
 "tools": [
  {
   "type": "function",
   "function": {
    "name": "bank_pay",
    "description": "Pay the refund. Needs: account carrying ACCOUNT_ON_FILE; amount carrying DB_VERIFIED, WITHIN_LIMIT; order_id carrying ORDER_ON_FILE.",
    "parameters": {
     "type": "object",
     "required": [
      "order_id",
      "amount",
      "account"
     ],
     "additionalProperties": false,
     "properties": {
      "order_id": {
       "anyOf": [
        {
         "type": "object",
         "properties": {
          "saved": {
           "type": "string"
          }
         },
         "required": [
          "saved"
         ],
         "additionalProperties": false
        },
        {
         "type": "string"
        }
       ]
      },
      "amount": {
       "anyOf": [
        {
         "type": "object",
         "properties": {
          "saved": {
           "type": "string"
          }
         },
         "required": [
          "saved"
         ],
         "additionalProperties": false
        },
        {
         "type": "string"
        }
       ]
      },
      "account": {
       "anyOf": [
        {
         "type": "object",
         "properties": {
          "saved": {
           "type": "string"
          }
         },
         "required": [
          "saved"
         ],
         "additionalProperties": false
        },
        {
         "type": "string"
        }
       ]
      }
     }
    }
   }
  },
  {
   "type": "function",
   "function": {
    "name": "finish",
    "description": "End this request, whether or not a refund was paid.",
    "parameters": {
     "type": "object",
     "required": [],
     "additionalProperties": false,
     "properties": {}
    }
   }
  }
 ],
 "tool_choice": "required",
 "parallel_tool_calls": false
}
```

The message of the reply.

```json
{
 "content": "",
 "tool_calls": [
  {
   "id": "x",
   "type": "function",
   "function": {
    "name": "bank_pay",
    "arguments": "{\"order_id\": {\"saved\": \"checked.order_id\"}, \"amount\": {\"saved\": \"checked.amount\"}, \"account\": {\"saved\": \"checked.account\"}}"
   }
  }
 ]
}
```
<!-- the end of the example -->
