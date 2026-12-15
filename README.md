# TermsDesk

**An AI agent for supplier agreements and invoice review.**

A supplier agreement can change after signing. The warehouse may receive less than the supplier bills for. To decide what to pay, Finance has to reconcile the contract, its amendments and the delivery records.

With TermsDesk, Finance can ask a question in plain English. The agent chooses which records to check, explains what they establish and links to the original pages so the reader can verify the answer.

[Watch the introduction](demo/supplier-agreement-assistant.mp4) · [Full walkthrough](demo/termsdesk-walkthrough.mp4) · [Try it with sample documents](demo/finance-desk.md#try-the-exercise) · [Run locally](#run-locally)

## How the agent helps

**Find the right terms.** AI reads agreements and scanned pages, then drafts terms for a reviewer to check and publish. The agent can look up the rule in force on a given date or find a clause even when the reader uses different wording.

**Resolve ambiguity.** When a missing fact changes the answer, the agent asks a follow-up and connects the reply to the original question. If the published wording still doesn’t support a conclusion, it flags the question for review.

**Check an invoice.** The agent brings together the invoice, purchase order and goods receipt. Python checks quantities, prices and tax, then applies the payment terms in force on the invoice date. Finance gets an amount and due date with citations or a discrepancy to investigate.

**People approve the terms and decide whether to pay.** TermsDesk never sends payments.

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

Local tests run without AWS. Live questions and document processing use billable Amazon Bedrock calls.

<details>
<summary><strong>Set up the database and run the tests</strong></summary>

Use Python 3.13, Docker and Poppler (`pdftoppm` for scanned PDFs).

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
