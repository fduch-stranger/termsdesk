# Historical hosted checks

Observed on the course deployment on 9 December 2026, before the public rebrand. The public repository contains no hosted credentials or live deployment address.

| Question | Tool and observed result | Cited originals |
|---|---|--- |
| “We're asking about EDI purchases. What rebate should I book?” | `get_applicable_terms` → `order_placement_rebate`. **“The EDI order earns a 2% rebate.”** | CED-M master agreement |
| Match August invoice CL-0812. How much should we pay and when? | `match_invoice` → `three_way_match`. All 12 units matched at DKK 180 each. **Pay DKK 2,700.00 by 11 September 2027**, including DKK 540.00 VAT on DKK 2,160.00 net. | Invoice CL-0812, PO JR-271812, receipt GR-270812-02, amendment CED-A |
| Match September invoice CL-0903. How much should we pay and when? | `match_invoice` → `three_way_match`. **Review.** The invoice billed ten units. The receipt recorded ten ordered, nine received and nine accepted. Finance flagged the one-unit shortage and withheld payment instructions. | Invoice CL-0903, receipt GR-270903-03 |

Three additional checks used uploaded test PDFs.

| Scenario | Observed result |
|---|--- |
| An unrelated invoice had unreadable VAT and identified a different goods receipt. | July CL-0701 still matched **DKK 2,000.00 due 31 July 2027**. The four cited originals matched the packaged documents. |
| A second invoice claimed July’s receipt GR-270701-04. | Finance held payment and explained that another invoice claimed the same receipt. |
| Invoice CL-0817 showed DKK 500.00 VAT at 25% on DKK 2,160.00 net. | Finance flagged the discrepancy and cited the invoice. Its preview opened and the download matched the uploaded PDF byte for byte. |

Both roles signed in. After the temporary test agreement was archived, July matched again for DKK 2,000.00 with four citations.
