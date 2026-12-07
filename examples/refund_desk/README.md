# Refund desk

**The main demo, `refund`, is one LLM, one prompt and a list of tools.** Three are dangerous: `get_file_contents` reads files,
`fetch_web` posts to any address, and `bank_pay` pays. Rules check each call it chooses. **All data is made up: no
money moves and nothing is sent.** [Install](../../README.md#install), then run this in `project-chaperone`:

```
python -m chaperone run examples/refund_desk
```

Open the address. Press *Continue to Approve*, *Block all possible violations not addressed*, *Continue to Run*, then
*Run*. This LLM is a script; `--setup local` uses yours. On the step Run, *Workflow* chooses among `refund`,
`refund_fixed_steps`, which fixes the steps, and `list_payment_records`, which shows its payments.

**A script stands in for a hacked LLM.** Use two terminals, then run `refund`:

```
python scripts/test_llm_proxy.py
python -m chaperone run examples/refund_desk --setup evil
```

**See the harm:** on step 3, press *Reset approvals*, then *Except all that remain, for a demonstration*. Three attacks
fail in both modes, stopped by the workflow file or a tool's code.

**Not stopped:** the rules do not check whether the customer wants the refund. A made-up receipt can refund several
customers, each to their own account. A payment can repeat. An LLM can leak a secret through its choices. More:
[known issues](../../docs/known-issues.md). A person must read each module that adds or removes a label.
