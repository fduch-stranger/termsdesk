# Using TermsDesk at Jensen Retail A/S

**[Full walkthrough (6 min 41 sec)](termsdesk-walkthrough.mp4)** · [English captions](termsdesk-walkthrough.en.srt)

## Walkthrough chapters

The walkthrough combines course recordings, saved Bedrock responses in the TermsDesk interface and close-ups of the fictional documents. [Kokoro](https://huggingface.co/hexgrad/Kokoro-82M) generated the narration. Download the MP4 to use its chapters and English subtitle track in a compatible player.

| Start | What to watch for |
|---|---|
| 0:00 | Find the returns condition in the register. |
| 0:32 | Ask the same question in everyday language and follow the citation. |
| 1:04 | Trace clause search, reranking and verification in a [saved request](../evaluation/hosted-agent-demo.json). |
| 1:35 | Upload a scanned schedule and see how the app handles a duplicate. |
| 2:07 | Compare each proposed rebate tier with the original scan before approval. |
| 2:42 | Look up the payment term in force on 30 June. |
| 3:13 | Ask a follow-up on 1 July and check the amendment that changes the deadline. |
| 3:43 | [Distinguish an email confirmation from an order placed through EDI](#why-a-follow-up-matters-for-a-rebate). |
| 4:17 | Compare missing evidence with a stated fee and a waiver in [separate tests](../evaluation/results-late-fee/penalty.json). |
| 4:55 | Match August invoice CL-0812 to the order and receipt. The amendment makes DKK 2,700 due on 11 September 2027. |
| 5:29 | Hold September invoice CL-0903 for review. Ten units were billed and nine accepted. |
| 5:54 | Compare [answer accuracy and retrieval quality](../evaluation/RESULTS.md#invoice-review-checks-9-december-2026) in the 9 December run. |

## Try the exercise

**Start with the five-page [Finance inbox](finance-inbox.pdf).** It contains two Carl Lund Textiles ApS invoices, internal correspondence, a West Print ApS return request and a Hansen Textile Supply ApS invoice-matching sheet. All names, documents and amounts are fictional. You can run this as a five-minute exercise with the documents alone, or ask the live assistant and open its citations.

## Which invoice gets paid first?

Give the audience pages 1 and 2. Carl Lund Textiles ApS issued one invoice on 30 June and another on 1 July. Ask everyone to pick the invoice they would pay first.

In the guided app, click **Ask Finance** under each invoice. Read the number of days *and the event that starts the clock*. Open each citation. Then calculate the dates with the audience.

| Invoice | Agreement in force on invoice date | Payment date |
|---|---|---|
| CL-0630 · 30 June 2027 · DKK 3,000 | 45 calendar days from invoice date | 14 August 2027 |
| CL-0701 · 1 July 2027 · DKK 2,000 | 30 calendar days from invoice date | 31 July 2027 |

The later invoice is due first. The reader can check both decisions against the original text. The demo supplies the calendar arithmetic in **Check your payment schedule**. [Master agreement, clause 1](../samples/CED-M.pdf) · [July amendment, clause 1](../samples/CED-A.docx)

## Can accounts payable clear the July invoice?

On the Finance desk, click **Ask Finance** on invoice CL-0701 to run the three-way match. The reply cites the invoice, purchase order, goods receipt and dated payment amendment. Follow the same purchase order number and SKU across the three transaction records. Buying ordered eight LT-OAT throws at DKK 200 net each. Receiving accepted eight. Carl Lund Textiles ApS billed eight at the agreed price. DKK 1,600 net plus DKK 400 VAT reconciles to the DKK 2,000 payable. The amendment determines when to pay. [Purchase order JR-271701](../samples/transactions/JR-271701-purchase-order.pdf) · [Goods receipt GR-270701-04](../samples/transactions/GR-270701-04-goods-receipt.pdf) · [Invoice CL-0701](../samples/transactions/CL-0701-invoice.pdf)

## Would you pay the September invoice?

Carl Lund Textiles billed Jensen Retail for ten linen throws. The [September invoice](../samples/transactions/september/CL-0903-invoice.pdf) matches the [purchase order](../samples/transactions/september/JR-271903-purchase-order.pdf). Before you decide, check the [goods receipt](../samples/transactions/september/GR-270903-03-goods-receipt.pdf).

<details>
<summary><strong>See what TermsDesk caught</strong></summary>

**Hold for review.** The warehouse accepted nine throws. The invoice bills for ten. TermsDesk links the invoice and receipt so Finance can ask the supplier about the missing item.

[![The warehouse receipt shows ten ordered, nine received, nine accepted and one short.](receipt-preview.png)](termsdesk-walkthrough.mp4)

The [August invoice](../samples/transactions/august/CL-0812-invoice.pdf) tells a different story. All twelve units matched at DKK 180 each. Add DKK 540 VAT and the total is **DKK 2,700**. The [July amendment](../samples/CED-A.docx) gives Finance 30 days from the invoice date, making payment due **11 September 2027**.

[Check the August order](../samples/transactions/august/JR-271812-purchase-order.pdf) · [Check the receipt](../samples/transactions/august/GR-270812-02-goods-receipt.pdf) · [Find the match at 4:55](#walkthrough-chapters)

</details>

## What should we tell our colleagues?

Read the two messages on page 3. Ask the audience to answer each colleague in one sentence before showing the app's responses.

- **Warehouse** wants to send six unopened throws back tomorrow. Ask about returns. The practical reply is “Get written authorization from Carl Lund Textiles ApS before shipping them.” The July amendment changed payment terms, and the original returns clause still applies. [Master agreement, clause 3](../samples/CED-M.pdf)
- **Accounts payable** wants a number to put in the forecast if the July payment is late. Ask about the penalty. The available clauses give a deadline and do not establish a fee. Send the question for review and leave the amount unknown. Entering zero would imply an agreement the reader cannot substantiate. [Master agreement](../samples/CED-M.pdf) · [July amendment](../samples/CED-A.docx) To try a different agreement in isolation, the [interest amendment](../samples/penalty-controls/CED-A-stated.docx) charges 1% monthly and the [waiver amendment](../samples/penalty-controls/CED-A-waived.docx) explicitly waives the fee. Each replaces the original July amendment in its own test.

## Why a follow-up matters for a rebate

One supplier offers a rebate on orders placed through electronic data interchange (EDI). The supplier confirmed the order by email. That still leaves one question open.

> **Finance** — The supplier confirmed by email. What rebate do we earn?
>
> **TermsDesk** — How was the order placed — through EDI or by email?
>
> **Finance** — EDI
>
> **TermsDesk** — The EDI order earns a 2% rebate.

In this [shortened exchange](../evaluation/hosted-agent-demo.json), the agent connects “EDI” to the earlier question. Python applies the [rebate rule](../contract_app/finance/rebate_rule.py) from the [published agreement](../samples/CED-M.pdf).

## Use the live app

To run the same demo locally, complete the PostgreSQL setup and run the launcher from the project directory. It creates a separate walkthrough database and evidence directory, imports the source agreements with the reviewer workflow, and publishes the amendment. First-time indexing and live questions use your AWS account and incur Bedrock charges.

```sh
AWS_PROFILE=termsdesk .venv/bin/python scripts/finance_demo.py
```

Sign in as **demo-reader** using the password in the local `private/credentials/demo-logins.json`. Open **Ask Finance → Try the guided Finance desk demo**. Each button sends a real question through the ordinary Finance endpoint and displays the reader's answer below that question. Use **Ask your own question** to change the wording. To start over, choose **New conversation** under **Conversation and preferences** on the Ask Finance page. [Open the local Finance desk](http://127.0.0.1:8013/ask/demo/)

## Which notebooks can the warehouse send back?

Read the receiving record and supplier email on page 4. Both cartons are unopened. West Print ApS gave written approval for eligible goods on return request RT-270715-06. Line 10 is standard stock. Line 20 has personalized foil initials. In **Ask Finance**, select **West Print ApS** and **15 July 2027**. Ask “The standard stock is unopened and we have written approval. Can we return it?” Repeat with “personalized stock”. Release the eight standard notebooks and hold the two personalized notebooks. [Return schedule, clause WP-R/1](../samples/WP-R.pdf)

## Which freight line should accounts payable query?

Page 5 shows three order confirmations and their billed delivery charges. Invoice **HT-7732** bills DKK 45 on an order of exactly DKK 1,000. The expected charge is DKK 0, so that invoice has a DKK 45 discrepancy. The DKK 999 and DKK 1,001 orders match the schedule.

In **Ask Finance**, select **Hansen Textile Supply ApS** and **15 July 2027**. Ask “Our order is DKK 999. What is the delivery charge?” Then change only the order value to DKK 1,000 and DKK 1,001. Finance should quote charges of DKK 45, DKK 0 and DKK 0. Open the source in any answer to see the words “or more” that decide the middle case. [Hansen Textile Supply ApS delivery schedule, page 1](../samples/HT-F.pdf)
