# TermsDesk evaluation

These results document the original course runs, before rebranding. Example identifiers have been anonymized. Older trials use earlier fictional supplier names.

## Invoice review checks, 9 December 2026

Two uploaded invoices had unreadable VAT. The first identified a different goods receipt, and Finance still matched July CL-0701 for DKK 2,000 due 31 July. The second named July’s receipt, GR-270701-04, and Finance held the payment for duplicate review. An unresolved receipt also requires review.

A separate invoice showed DKK 500 VAT at 25% on DKK 2,160 net. Finance flagged the discrepancy, cited the invoice, and its download matched the uploaded PDF byte for byte. A local API test also checked the case where the invoice and PO each add up but give different VAT rates. Both source links opened. [Live upload tests](test_purchase_layouts.py) · [Invoice matching tests](../tests/test_three_way.py)

All 213 local regression tests passed. Of 69 live Bedrock tests, 68 passed on the first full run. The VAT test used the wrong Django interface to read the streamed PDF. After correcting that assertion, its live rerun passed the byte comparison. The 20 course cases returned the expected facts, decisions and exact citations in both configurations. On the separate seven-question benchmark, vector search placed the expected source first on 3/7 and in the top three on 7/7. Reranking placed it first on 7/7.

## Local purchase reader and rebate interpretation, 9 December 2026

A fresh local Finance database ingested the nine original July, August and September purchase PDFs. Bedrock extracted and checked the fields on each page. Python matched the stored fields at question time. The Finance API returned DKK 2,000 due 31 July and DKK 2,700 due 11 September, with the original four sources for each. September went to review with two working links: the invoice showed ten units billed and the goods receipt showed nine accepted. The same August and September outcomes were verified on EC2. [Hosted checks](../deployment/VERIFIED.md)

Four additional Finance API cases uploaded newly generated PDFs into empty local test databases. Reordering the fields and renaming the PO label preserved the August result. An image-only invoice also matched. A receipt with 12 received and 11 accepted triggered a cited review; an unreadable accepted quantity on a scan produced review without a payment instruction. These checks cover one-page English records, one SKU and DKK. The worker stores the verified fields once per document. New layouts can still require review.

All 205 local regression tests passed. The existing live tool scenarios again covered nine dated lookups, seven clause searches and eight invoice requests. Some Bedrock requests were throttled and retried.

The original 44 live wording cases passed, including “We're asking about EDI purchases.” Six additional variations also passed. Four full Finance questions checked the 2% EDI rate, emailed placement and the request for clarification when only confirmation was known. The fixed 20-case pack again returned the expected facts, decisions and exact citations with reranking enabled and disabled. [Wording and Finance checks](test_question_meaning.py) · [Upload experiments](test_purchase_layouts.py)

## Model-based Finance routing, 8 December 2026

The 20 course cases passed with the expected facts, status and exact citations in each retrieval configuration. All four live late-fee controls and 199 local regression tests passed.

The local Finance API ran against live Bedrock. In eight additional questions, three dated lookups and five clause searches returned the expected route, answer status and exact source IDs. A fee search returned review on 1 July, then cited a 1% monthly fee on 1 August when a separate settlement schedule took effect. The July invoice matched DKK 2,000.00 due 31 July 2027, citing the invoice, purchase order, goods receipt and amendment. A confirmation-only rebate question requested the placement channel. Replying “EDI” resolved the rebate, while changing the subject retrieved the payment deadline.

The transaction interpreter passed 43 of 44 live wording cases. All freight and returns cases passed, including the DKK 999/1,000/1,001 threshold and written approval for a different order. The missed wording was “We're asking about EDI purchases. What rebate should I book?” The interpreter treated the placement as unknown. The expected channel was EDI. These counts describe the recorded run on the synthetic corpus. [Live scenarios](test_question_meaning.py)

### Coverage by selected tool

The original 20-case pack recorded 16 primary lookup selections and four cases without a Finance tool in each configuration. It recorded zero primary clause searches or invoice matches. The dedicated single-turn API suite checks the selected tool as well as status, answer and sources. Its first nine scenarios passed in the routing run above. The next 13 passed in a separate live run. Two further invoices passed through the live Finance API with the three purchase record sets available together.

| Selected tool | Passing single-turn scenarios | Outcomes checked |
|---|---:|---|
| `get_applicable_terms` | 9 | Payment terms before and after the amendment, another supplier’s 60-day term from receipt, emailed-order rebate, freight below/at/above DKK 1,000, standard and personalized returns. |
| `search_clauses` | 7 | Exact returns and payment wording, a fee before and after its effective date, a missing dispute procedure, and a second supplier’s payment wording and absent returns clause. |
| `match_invoice` | 8 | Two successful July requests (reference or month) and a second payable invoice in August. Five holds cover wrong PO, unknown invoice, another supplier’s invoice, archived receipt and a September delivery shortage. Each hold checks the reason and empty citations. |

The counts exclude multi-turn clarification tests, the four fee controls, the 44 direct fact-extraction cases and the seven-question retrieval benchmark. The invoice mismatch tests also exercise 12 altered record fields directly in the reconciler. [Router and API scenarios](test_question_meaning.py) · [Invoice reconciliation tests](../tests/test_three_way.py)

The August invoice CL-0812 matched 12 units at DKK 180 each. Finance returned DKK 2,700 including VAT, due 11 September 2027, citing CL-0812, JR-271812, GR-270812-02 and CED-A. For September invoice CL-0903 the PO and invoice both showed ten units, while the receipt showed nine accepted. Finance returned “The posted goods receipt does not confirm the entire invoiced line.” with no citations. [August records](../samples/transactions/august/) · [September records](../samples/transactions/september/)

## Earlier course verification

The same 20 cases were submitted to the local Finance application with the course Bedrock models before and after the late-fee change. The case definitions and scoring rules stayed fixed. Results count answers with the expected decision, facts and exact citations.

| Retrieval | Before | After | Expected sources retrieved after | Median / p95 after | Estimated QA cost after |
|---|---:|---:|---:|---:|---:|
| Vector search | 20/20 | 20/20 | 13/13 | 1.12 / 1.56 s | $0.001923 |
| Vector search with reranking | 20/20 | 20/20 | 13/13 | 1.32 / 2.04 s | $0.002912 |

Latency includes recorded request attempts and excludes the test runner’s retry delays. Cost covers recorded Finance inference and reranking. The suite includes an intentional provider-failure case. [New outputs](results-late-fee/) · [Case definitions](../supplier-terms-test-pack.json) · [Scoring rules](report.py)

After the Finance code was reorganized on 8 December, a fresh Bedrock run again scored 20/20 with exact source binding in both configurations. The reviewer workflow also extracted all three printed tiers from the original scanned schedule, including the 0% tier, and linked the draft to page 1.

## Late-payment questions

The original demo showed Finance accepting the statement that no fee appeared in the passages, citing a deadline as support. The revised verifier requires the model to identify a complete sentence from the cited contract that directly supports the answer, including any rate, period and conditions. When the cited text only sets a deadline, Finance returns **Needs review** with no fee citation. The targeted check recognizes explicit English late-payment questions. The general support check handles other questions. [Original recording traces](hosted-agent-demo.json)

| Test through the Finance API | Result | Citation |
|---|---|---|
| Original question after the five preceding demo turns | Needs review | None |
| Second wording in a fresh conversation | Needs review | None |
| Publish a clause charging interest on an overdue invoice | 1% per month on the unpaid balance | Test July amendment, paragraph 13 |
| Replace that test setup with a clause explicitly waiving fees and interest | Waived | Test July amendment, paragraph 13 |

The [stated fee](../samples/penalty-controls/CED-A-stated.docx) and [fee waiver](../samples/penalty-controls/CED-A-waived.docx) files are the actual Word documents used in the test. Each positive control adds one sentence to the original payment paragraph in a separate copy of the July Word amendment. Both copies went through publication in independent test transactions. Neither changes the course supplier’s actual demo agreement. In a separate exploratory run, the fee was filed under “other” in its own schedule. The agent chose a payment-only lookup, retrieved just the deadline, and returned review. A verifier cannot recover a clause omitted by retrieval. [Standalone-schedule trace](late-fee-lookup-limit.json)

The fixed-draft regression also submits the original weak answer directly to the verifier, so a good generation alone cannot hide a verifier regression. [Full answers, source quotes and request traces](results-late-fee/penalty.json) · [Live checks](test_late_fee.py) · [Fixed-draft tests](../tests/test_late_fee.py)

Run the four checks with the same environment variables as the [live course evaluation](../README.md), selecting `evaluation/test_late_fee.py`. The output is `penalty.json`. To score the 20 saved cases, run `.venv/bin/python evaluation/report.py evaluation/results-late-fee`.

## How the answers improved

The earlier free-form prompt produced the correct answer and exact citations in 12/20 cases with vector search and 13/20 with reranking. Preserving approved clause wording raised both scores to 18/20. Two false abstentions remained, one on the email rebate and one on the proposed July payment date. The dated lookup had retrieved the correct text. Revising how Finance composed and verified those answers brought both configurations to 20/20.

Applying the rebate, freight and returns conditions in code reduced wrong drafts accepted on a separate fixed replay to 0/8 while retaining 9/9 correct drafts.

## Retrieval comparison

The seven-question search benchmark forces the semantic path in both configurations, so an agent's decision to use a structured lookup cannot hide the reranker's effect. It compares eligible published passages from the selected supplier only.

| Retrieval mode | Correct at rank 1 | Correct in top 3 | Mean reciprocal rank | Median search time | Estimated cost |
|---|---:|---:|---:|---:|---:|
| Titan vector search | 6 / 7 | 7 / 7 | 0.929 | 108 ms | $0.000019 |
| Same candidates, Amazon Rerank | 7 / 7 | 7 / 7 | 1.000 | 321 ms | $0.007019 |

Reranking moved the current payment clause above a returns clause for the July-date question. It added cost and about 213 milliseconds at the median. It improved ranking without increasing end-to-end accuracy on this small dataset. The first, unpaced comparison encountered throttling on five of seven rerank attempts and preserved the original ordering. The later comparison spaced rerank requests 35 seconds apart and had zero fallbacks. Waiting between requests is excluded from the measured request times. [Per-question ranking and timings](ranking/retrieval.json)

## Limits and reproduction

The corpus is small and English-language. The July match supports single-line DKK invoices in the supplied layouts. Uncertain amounts, missing sources and conflicting terms require review. The injected-failure case tests error handling. It does not measure provider availability. The one-host deployment has maintenance downtime.

To score the saved answers, run `.venv/bin/python evaluation/report.py evaluation/results-late-fee`. The [setup guide](../README.md) includes the command for a new live run. [Upload, replacement and scanned-table evidence](ingestion.md)
