# TermsDesk

**TermsDesk helps Finance teams ask questions about supplier agreements and check invoices against what was ordered and received.**

The answer to “Can we pay this invoice?” may depend on a contract amendment, a purchase order and a warehouse receipt. The TermsDesk AI agent finds the relevant records, explains how they affect the decision and links to the original evidence.

[Watch the short introduction](demo/supplier-agreement-assistant.mp4) · [Full walkthrough](demo/termsdesk-walkthrough.mp4) · [Chapters and captions](demo/finance-desk.md) · [Run locally](#run-locally)

## What the agent does

- **Chooses where to look.** Give it a supplier, a date and a question. It can look up the term in force, search contract clauses by meaning or match an invoice to an order and receipt.
- **Asks for missing facts.** It uses the conversation to interpret a short reply and apply the right condition.
- **Flags uncertainty.** If the contract doesn’t support an answer, the agent asks for review. If the invoice and receipt disagree, it shows the discrepancy and links both records.

## Why a follow-up matters

One supplier offers a rebate on orders placed through electronic data interchange (EDI). An email confirming the order tells Finance nothing about how it was placed.

> **Finance** — The supplier confirmed by email. What rebate do we earn?
>
> **TermsDesk** — How was the order placed — through EDI or by email?
>
> **Finance** — EDI
>
> **TermsDesk** — The EDI order earns a 2% rebate.

In this [shortened exchange](evaluation/hosted-agent-demo.json), the agent connects “EDI” to the earlier question. Python applies the [rebate rule](contract_app/finance/rebate_rule.py) from the [published agreement](samples/CED-M.pdf).

## Who makes the decision?

AI drafts contract terms from uploaded documents. A reviewer checks each draft against the original page before publishing it. For invoices, Python checks quantities, prices and tax. **Finance decides whether to pay.** TermsDesk never sends payments.

## Inside the project

The [Finance workflow](contract_app/finance/graph.py) uses LangGraph to route questions and Amazon Bedrock to interpret them. Django controls access to the records.

<details>
<summary><strong>Trace the three paths through the code</strong></summary>

```mermaid
flowchart TD
    Q[Finance question] --> T{Select a tool}
    T --> L[Look up a dated term]
    T --> C[Search published clauses]
    T --> M[Match an invoice]
    L --> E[Apply rules and check evidence]
    C --> E
    M --> P[Compare invoice, order and receipt]
    E --> A[Answer with sources, clarify or request review]
    P --> I[Show amount and due date or request review]
```

- **Dated lookup** uses the [fact reader](contract_app/finance/order_facts.py) for conditional rules such as rebates, freight and returns.
- **Clause search** [ranks eligible passages](contract_app/finance/retrieval.py) by meaning. The [verifier](contract_app/finance/verification.py) checks whether the cited text supports the answer.
- **Invoice matching** uses [fields extracted on upload](contract_app/finance/purchase_reader.py). [Python checks the records](contract_app/finance/three_way.py) and applies the payment term in force on the invoice date.

PostgreSQL stores approved terms, effective dates, evidence references and cached vectors. The Bedrock client uses Nova for document reading and question handling, Titan for embeddings and Amazon Rerank for optional passage ranking.

[Contract extraction](contract_app/ai_extraction.py) · [Bedrock client](contract_app/ai/bedrock.py) · [Architecture diagram](deployment/architecture.png)

</details>

The videos use fictional records and saved model responses. Invoice tests cover single-page English documents with one product line in DKK. Other layouts may need review.

[Evaluation and limitations](evaluation/RESULTS.md) · [AWS deployment](deployment/README.md) · [Hosted checks](deployment/VERIFIED.md) · [Course requirements](PROJECT-SCOPE.md)

## Run locally

The [guided exercise](demo/finance-desk.md#try-the-exercise) works with the sample documents alone. Local tests need PostgreSQL. Live questions and document processing use billable Amazon Bedrock calls.

<details>
<summary><strong>Set up the database and run the tests</strong></summary>

Use Python 3.13, Docker and Poppler (`pdftoppm` for scanned PDFs). You can run the local tests without AWS.

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python scripts/dev_setup.py
```

Setup starts PostgreSQL on `127.0.0.1:55459` and creates local settings in the ignored `private/` directory. Once PostgreSQL is ready, run the migration and tests.

```sh
.venv/bin/python manage.py migrate
.venv/bin/python -m pytest
```

</details>

<details>
<summary><strong>Start the Finance desk and ask a live question</strong></summary>

After local setup, configure an AWS profile named `termsdesk` with Bedrock access in Frankfurt (`eu-central-1`). The launcher seeds a separate local database with the fictional agreements and purchase records.

```sh
AWS_PROFILE=termsdesk .venv/bin/python scripts/finance_demo.py
```

Open the [Finance desk](http://127.0.0.1:8013/ask/demo/) as `demo-reader`. Generated passwords are in `private/credentials/demo-logins.json`. Choose **Ask Finance**, select **Carl Lund Textiles ApS** and **4 September 2027**, then ask “Match invoice CL-0903. What should we pay?”

</details>

<details>
<summary><strong>Try the reviewer workflow</strong></summary>

Start the worker in a second terminal and sign in as `demo-reviewer`.

```sh
AWS_PROFILE=termsdesk .venv/bin/python scripts/finance_demo.py --worker
```

Upload the [scanned rebate schedule](samples/CED-R-scan.pdf), check the index entry and open the agreement. Choose **Draft contract terms**. Compare each threshold and rate with the original page before approving the draft.

</details>

<details>
<summary><strong>Score saved answers or run fresh evaluations</strong></summary>

Score the earlier saved 20-case run offline with Python.

```sh
python3 evaluation/report.py evaluation/results-late-fee
```

For fresh, billable Bedrock runs, complete local setup and authenticate the AWS profile first.

```sh
(
  export AWS_PROFILE=termsdesk COURSE_EVAL=live COURSE_EVAL_OUTPUT=private/evaluation
  .venv/bin/python -m pytest -s evaluation/test_live.py::test_eval
  .venv/bin/python -m pytest -s evaluation/test_late_fee.py
  .venv/bin/python -m pytest evaluation/test_question_meaning.py evaluation/test_purchase_layouts.py
  .venv/bin/python -m pytest evaluation/test_live.py::test_scanned_rebate_schedule
  python3 evaluation/report.py private/evaluation
)
```

</details>

## Background and license

TermsDesk grew from an experimental contract review app. This course project added the Finance graph, AI-assisted document ingestion, invoice matching, evaluation and deployment. It was developed with AI assistance.

The TermsDesk code and documentation are licensed under the [MIT License](LICENSE). Bundled PDF.js components, fonts and codecs retain their [own licenses and notices](contract_app/static/contracts/vendor/pdfjs/).
