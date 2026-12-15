# TermsDesk – Supplier Agreement Assistant

Finance readers ask which supplier term applies on a given date. Contract reviewers check extracted terms against the originals before publishing them.

**[Watch the full walkthrough (6 min 41 sec)](demo/termsdesk-walkthrough.mp4)** · [Chapter guide](demo/finance-desk.md#walkthrough-chapters) · [English captions](demo/termsdesk-walkthrough.en.srt)

Follow a warehouse question from the register to the source clause. See how a reviewer checks a scanned agreement, then watch Finance match an August invoice and flag a September shortage. The demos replay saved results from Bedrock runs with fictional documents.

[70-second introduction](demo/supplier-agreement-assistant.mp4) · [Try the exercise](demo/finance-desk.md#which-invoice-gets-paid-first) · [Requirements map](PROJECT-SCOPE.md)

This teaching project does not initiate payments.

## Follow a Finance question through the code

| Where to start | What happens there |
|---|---|
| [Finance graph](contract_app/finance/graph.py) | Start at `build_graph()`. Bedrock selects a dated lookup, clause search, or invoice match. When a lookup finds a supported order rule, [fact extraction](contract_app/finance/order_facts.py) interprets the reader’s words and checks the facts against the question. Python applies the rule. On upload, the [purchase reader](contract_app/finance/purchase_reader.py) extracts page-backed fields. For invoices Python performs [three-way matching](contract_app/finance/three_way.py) for the amount, due date and four sources. |
| [Retrieval](contract_app/finance/retrieval.py) | Both clause tools use published evidence for the selected supplier and date. Search can rerank the eligible passages. |
| [Answer verification](contract_app/finance/verification.py) | The graph validates the draft and resolves every cited ID against the retrieved passages. The support check then asks whether those clauses establish the answer. A deadline alone sends a penalty question to review. |
| [Document extraction](contract_app/ai_extraction.py) | `run()` turns numbered document passages into cited reviewer drafts. Extraction, indexing and Finance use the [shared Bedrock client](contract_app/ai/bedrock.py). |

## Technical choices

| Choice | Why it fits this application |
|---|---|
| Python 3.13, Django 5.2 and PostgreSQL | One application serves the custom screens and authenticated API. Database transactions keep approvals, effective dates and evidence references together. Exact vector search over the eligible clauses is sufficient for the course corpus. |
| LangGraph 1.2 | A question follows a testable path through tool selection, retrieval, generation and verification. Django retains control over user access and publication. |
| Amazon Bedrock in Frankfurt | Nova Lite v1 reads scanned pages, chooses tools and checks answers. Nova 2 Lite interprets purchase-order placement and reads and verifies purchase document fields. Nova Pro v1 interprets freight and returns facts. Both check extracted facts against the reader’s question. Titan Text Embeddings v2 produces reusable 256-dimensional vectors. Amazon Rerank v1 lets the evaluation compare relevance and cost on the same candidates. The hosted app uses its EC2 role. |
| EC2, private S3 and CloudWatch | One small host runs the web service and worker. S3 retains versioned backups and CloudWatch correlates requests with logs. The trade-off is downtime during host maintenance. |

[Exact package versions](requirements.txt) · [Architecture diagram](deployment/architecture.png) · [AWS installation, costs and cleanup](deployment/README.md)

## Local setup

Use Python 3.13, Docker, and an empty PostgreSQL database for this edition. The application ships one initial schema migration. Install Poppler (`pdftoppm`) for scanned PDFs. From the extracted project directory, run:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python scripts/dev_setup.py
```

Setup starts PostgreSQL on loopback port 55459 and writes private runtime settings. Once PostgreSQL is ready, run:

```sh
.venv/bin/python manage.py migrate
.venv/bin/python -m pytest
```

## Try the Finance desk

The walkthrough uses billable inference. Configure your local `termsdesk` AWS profile for Bedrock access in Frankfurt. The launcher creates a separate local database and seeds it with the fictional agreements and purchasing records.

```sh
AWS_PROFILE=termsdesk .venv/bin/python scripts/finance_demo.py
```

Open the [local Finance desk](http://127.0.0.1:8013/ask/demo/) and sign in as `demo-reader`. Generated credentials are in `private/credentials/demo-logins.json`. Follow the [Finance desk exercise](demo/finance-desk.md) to check a July invoice against the order, receipt and amendment.

For the reviewer workflow, sign in as `demo-reviewer` at the same address. Start the document worker in a second terminal:

```sh
AWS_PROFILE=termsdesk .venv/bin/python scripts/finance_demo.py --worker
```

Upload a sample PDF or DOCX, inspect its index details, then select **Draft contract terms** on the agreement. Check the proposed wording and citation before approving it.

## Reproduce the evaluation

Score the packaged results offline with Python. From the project directory:

```sh
python3 evaluation/report.py evaluation/results-late-fee
```

To collect fresh results, complete local setup and authenticate the `termsdesk` AWS profile. The live checks cover the 20 course cases in both retrieval configurations, four late-fee controls, paraphrased questions for lookup and search, transaction facts, and the original scanned rebate schedule. They use billable Bedrock inference.

```sh
AWS_PROFILE=termsdesk COURSE_EVAL=live COURSE_EVAL_OUTPUT=private/evaluation .venv/bin/python -m pytest -s evaluation/test_live.py::test_eval
AWS_PROFILE=termsdesk COURSE_EVAL=live COURSE_EVAL_OUTPUT=private/evaluation .venv/bin/python -m pytest -s evaluation/test_late_fee.py
AWS_PROFILE=termsdesk COURSE_EVAL=live .venv/bin/python -m pytest evaluation/test_question_meaning.py evaluation/test_purchase_layouts.py
AWS_PROFILE=termsdesk COURSE_EVAL=live .venv/bin/python -m pytest evaluation/test_live.py::test_scanned_rebate_schedule
python3 evaluation/report.py private/evaluation
```

The [evaluation report](evaluation/RESULTS.md) covers prompt iterations, the seven-question retrieval benchmark, timing, cost estimates and known limitations. The [deployment guide](deployment/README.md) explains how to run your own deployment.

## Project background

TermsDesk builds on an earlier experimental contract review application. It extends the agreement models, evidence processing, approval workflow and UI with AI-assisted ingestion, a Finance graph, evaluation and deployment. The project was developed with AI assistance. The bundled PDF.js license and notices are under [vendor/pdfjs](contract_app/static/contracts/vendor/pdfjs/).
