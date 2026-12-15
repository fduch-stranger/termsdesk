# TermsDesk

**An AI agent for supplier agreements and invoice review.** Ask a question in plain English and see the evidence behind the answer.

<a href="demo/termsdesk-walkthrough.mp4">
  <picture>
    <source media="(max-width: 550px)" srcset="demo/termsdesk-mobile.svg">
    <img src="demo/termsdesk.svg" width="100%" alt="Can we send unopened stock back? TermsDesk finds the returns clause on page 1 of the supplier agreement. It requires written authorization. Watch the full walkthrough.">
  </picture>
</a>

**[Watch the full walkthrough (6:41)](demo/termsdesk-walkthrough.mp4)** · [Chapters and captions](demo/finance-desk.md) · [Try the sample documents](demo/finance-desk.md#try-the-exercise) · [Run locally](#run-locally)

## How the agent works

A warehouse colleague says “send stock back.” The [agreement](samples/CED-M.pdf) calls it “merchandise returns.” TermsDesk finds the clause by meaning, checks that it supports the answer and links back to the page.

Other questions need different tools. A payment deadline depends on which amendment was in force. An invoice needs a check against the purchase order and the goods receipt. **The agent chooses the tool. Python checks the numbers. Finance decides whether to pay.**

```mermaid
flowchart TD
    Q[Question + supplier + date] --> T{Select a tool}
    T --> L[Look up a dated term]
    T --> S[Search contract clauses]
    T --> M[Match an invoice]
    L --> V[Check the answer against the evidence]
    S --> V
    M --> P[Compare order, receipt and invoice]
    V --> R[Answer with sources, ask a follow-up or flag for review]
    P --> I[Report amount and due date or flag a discrepancy]
```

## Explore the code

Start with [`build_graph()`](contract_app/finance/graph.py). LangGraph defines the routes, Amazon Bedrock interprets the question, and Django limits the records each reader can access.

| If you want to… | Start here |
|---|---|
| Change how the agent picks a tool | [Tool definitions and prompts](contract_app/finance/prompts.py) → [Routing and state](contract_app/finance/graph.py) |
| Trace a citation from a scanned agreement | [Extract draft terms](contract_app/ai_extraction.py) → [Search approved clauses](contract_app/finance/retrieval.py) → [Verify support](contract_app/finance/verification.py) |
| Handle a missing order detail | [Extract facts](contract_app/finance/order_facts.py) → [Apply the rebate rule](contract_app/finance/rebate_rule.py) |
| Investigate an invoice discrepancy | [Read purchase documents](contract_app/finance/purchase_reader.py) → [Match the records](contract_app/finance/three_way.py) → [Test the decision](tests/test_three_way.py) |

The walkthrough uses fictional records and replays saved responses. Reviewers approve extracted terms before publication. Invoice tests cover single-page English documents with one product line in DKK. TermsDesk never sends payments.

[Architecture](#architecture) · [GraphRAG roadmap](GRAPHRAG.md) · [Evaluation and limitations](evaluation/RESULTS.md) · [AWS deployment](deployment/README.md) · [Hosted checks](deployment/VERIFIED.md) · [Course requirements](PROJECT-SCOPE.md)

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

To trace a single decision without AWS, run the [unsupported penalty test](tests/test_finance.py). It checks that the agent flags a claim for review when the cited clause fails to support it.

```sh
.venv/bin/python -m pytest -q tests/test_finance.py::test_existing_citation_cannot_justify_an_unsupported_penalty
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

## Architecture

**When does an amendment change a Finance answer?** The [indexing worker](contract_app/knowledge.py) can store the text and its vectors before anyone approves the change. Finance can use the new term only after a reviewer publishes it and only for dates when it applies.

[![TermsDesk architecture. Django accepts uploads. The worker indexes documents and extracts purchase records. Reviewers publish dated terms. LangGraph routes Finance questions to lookup, search or invoice matching. The first two check answers against citations. The third reconciles records in Python.](demo/architecture.svg)](demo/architecture.svg)

**Follow one amendment through the system.** The [July amendment](samples/CED-A.docx) changes payment terms from 45 days to 30. [Clause search](contract_app/finance/retrieval.py) filters published passages by workspace, supplier and date before ranking them. [Invoice matching](contract_app/finance/three_way.py) uses the invoice date, even if Finance asks weeks later. That’s why the 1 July invoice falls due **before** the 30 June invoice. [Compare the two invoices](demo/finance-desk.md#which-invoice-gets-paid-first).

[Database models](contract_app/models.py) · [Bedrock calls](contract_app/ai/bedrock.py) · [AWS deployment diagram](deployment/architecture.png)

## GraphRAG roadmap

**Which invoices did the July amendment affect?** Today, Finance can start with one invoice and check which term applied. The proposed graph search would let Finance start with the amendment, follow the links to invoices and show the evidence for each decision.

The [GraphRAG design guide](GRAPHRAG.md) walks through that example, then explores how reviewers could confirm new relationships and how Finance could spot shared risks across suppliers. It includes five diagrams and [tests for the proposed changes](GRAPHRAG.md#how-to-evaluate-the-proposal).

## Background and license

TermsDesk grew from an experimental contract review app. This course project added the Finance graph, AI-assisted document ingestion, invoice matching, evaluation and deployment. It was developed with AI assistance.

The TermsDesk code and documentation are licensed under the [MIT License](LICENSE). Bundled PDF.js components, fonts and codecs retain their [own licenses and notices](contract_app/static/contracts/vendor/pdfjs/).
