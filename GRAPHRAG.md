# GraphRAG for TermsDesk Finance

**Design proposal · Three phases**

The current app uses LangGraph to run the Finance workflow. The graph search tool, interactive map and portfolio reports described below are planned extensions.

[Current architecture](README.md#architecture) · [Finance walkthrough](demo/finance-desk.md) · [Evaluation baseline](evaluation/RESULTS.md)

**Which invoices did the July amendment affect?** In the [Finance inbox](demo/finance-inbox.pdf), Carl Lund Textiles ApS issued two invoices a day apart. The July invoice falls due two weeks before the June invoice. Finding the amendment gives us the new payment period. To explain the difference, we also need the invoice dates, the clause the amendment replaced and the date the change took effect.

Graph-based retrieval-augmented generation (GraphRAG) uses relationships between records to decide which evidence to give a language model. In TermsDesk, a reviewer should be able to follow the same path from the answer back to each original document.

| Phase | Finance question | What we would build |
|---|---|---|
| [1. Linked records](#phase-1-retrieve-evidence-across-linked-records) | Which invoices did the July amendment affect? | A graph of verified records, a retrieval tool and an interactive evidence map |
| [2. Relationship extraction](#phase-2-discover-relationships-in-documents) | Which subsidiaries use the same carrier? | Evidence-backed proposals for new entities and links, with reviewer confirmation |
| [3. Portfolio summaries](#phase-3-find-and-summarize-communities) | Where do we depend on a single carrier? | Groups of related entities, source-linked reports and portfolio search |

## What exists today

TermsDesk already uses two kinds of graph. The [LangGraph workflow](contract_app/finance/graph.py) connects **steps** such as selecting a tool, collecting evidence and checking citations. The [contract model](contract_app/models.py) connects **business records**. A `ReplacementEdge` points from an earlier term to its successor and records the reviewed revisions, dates and scope.

The [dated lookup](contract_app/services.py) follows eligible replacement links and flags conflicting successors. [Clause retrieval](contract_app/finance/retrieval.py) uses the resulting published evidence for category lookup or vector search with optional reranking. [Three-way matching](contract_app/finance/three_way.py) checks an invoice against the referenced purchase order, receipt and payment term. The proposed graph would let Finance start at other points, such as an amendment, and trace the affected records in either direction.

One [saved late-fee question](evaluation/late-fee-lookup-limit.json) shows why this matters. The payment lookup found a deadline. The fee was in a separate schedule classified as `other`, so the assistant correctly requested review with the evidence it had. A confirmed link to that schedule could bring the fee clause into the answer. The [support check](contract_app/finance/verification.py) would still need to verify the fee against the quoted text.

## Phase 1. Retrieve evidence across linked records

### Walk through the July amendment

Use the two [demo invoices](demo/finance-inbox.pdf) as a small, checkable example. The diagram shows the relationships a reviewer would see after resolving each invoice date. Dotted arrows show calculated applicability. Solid arrows show document relationships and references.

```mermaid
flowchart LR
    M["Master agreement"] -->|defines| T45["45 days"]
    A["July amendment"] -->|defines| T30["30 days"]
    T45 -->|replaced from 1 July| T30
    J["CL-0630 · 30 June"] -.->|uses| T45
    K["CL-0701 · 1 July"] -.->|uses| T30
    K -->|references| P["Order JR-271701"]
    K -->|claims| R["Receipt GR-270701-04"]
```

| Invoice date | Applicable evidence | Due date | Affected by the change? |
|---|---|---|---|
| CL-0630 · 30 June 2027 | [Master agreement, clause 1](samples/CED-M.pdf) · 45 calendar days from invoice date | 14 August 2027 | No |
| CL-0701 · 1 July 2027 | [July amendment, clause 1](samples/CED-A.docx) · 30 calendar days from invoice date | 31 July 2027 | Yes |

For this pair, **only CL-0701 is affected**. The amendment changes the payment period. The original returns clause still governs returns. Following the supplier link finds both invoices. Checking the clause and the invoice date tells us which one changed.

1. Start at the amendment and identify the confirmed replacement of the payment term. Find candidate invoices for the same supplier within the reader’s workspace.
2. Resolve the term separately for each invoice using its business date and relevant scope. If two successors compete or the source is pending review, explain what needs review.
3. Calculate the due date in Python. Return the invoice, the applicable clause and the replacement evidence. If the reader also asks whether the amount reconciles, run the existing three-way check against the [invoice](samples/transactions/CL-0701-invoice.pdf), [order](samples/transactions/JR-271701-purchase-order.pdf) and [receipt](samples/transactions/GR-270701-04-goods-receipt.pdf).
4. Report the scope of the answer. The example covers two invoices in the handout. A claim about every invoice requires a complete set of eligible records for the period.

### How the retrieval tool would work

Keep PostgreSQL as the source of truth. Build a small, directed NetworkX graph from eligible records for the first prototype. Use stable IDs as node keys and preserve separate relationships when two records have several links. A graph assembled from existing records needs no model calls to infer those links.

```mermaid
flowchart TD
    Q["Resolve reader, workspace, supplier and date"] --> T{"Choose a Finance tool"}
    T --> L["Dated lookup"]
    T --> V["Clause search"]
    T --> G["Proposed graph search"]
    T --> M["Invoice match"]
    G --> D["Follow permitted links and check dates and scope"]
    D --> E["Collect source passages and references"]
    L --> E
    V --> E
    E --> C["Check citations and support for the answer"]
    M --> F["Reconcile records in Python"]
    C --> O["Answer, clarify or request review"]
    F --> O
    classDef proposed fill:#dcfce7,stroke:#15803d,color:#14532d
    class G,D proposed
```

Add a proposed `search_knowledge_graph` tool beside the existing Finance tools. The model can propose a starting entity, relationship types, direction and target. The server resolves identifiers, limits traversal depth and result count, and enforces access at every step. A truncated search must disclose partial coverage. Use vector search to locate relevant wording within the eligible sources when needed.

An **interactive evidence map** would show the same records the tool used. A reviewer could select an invoice, change the business date and open a clause at the cited page or paragraph. Selecting an edge would show its direction, effective dates, scope and supporting quotation. Changing the date should rerun the dated lookup so the map and answer agree.

## Phase 2. Discover relationships in documents

Imagine a new logistics schedule containing the following fictional wording. The companies in this example are separate from the course demo.

> Cedar Denmark A/S is a subsidiary of Nordic Retail Group. Under this agreement, Cedar Denmark A/S uses DHL for deliveries to Denmark from 1 July 2027.

The model would extract candidate facts from the numbered passage. Each claim needs its own evidence. The carrier relationship applies to a particular destination and period. Extending it to every shipment would overstate what the schedule establishes.

```json
{
  "source": "Cedar Denmark A/S",
  "relationship": "USES_CARRIER",
  "target": "DHL",
  "destination": "Denmark",
  "effective_from": "2027-07-01",
  "evidence": "Under this agreement, Cedar Denmark A/S uses DHL for deliveries to Denmark from 1 July 2027."
}
```

### From extracted text to a confirmed link

```mermaid
flowchart TD
    P["Passage and source locator"] --> X["Model proposes entities and relationships"]
    X --> V["Verify quote and resolve identities"]
    V --> R{"Reviewer decision"}
    R -->|Ambiguous| U["Request clarification"]
    R -->|Reject| H["Keep review history"]
    R -->|Confirm| L["Publish link with dates and scope"]
    L --> I["Refresh affected graph and summaries"]
```

| Proposed record | What to keep | Why |
|---|---|---|
| Entity | Stable ID, type, canonical name, aliases and registration identifiers | Distinguish similarly named companies and reconcile spelling variants |
| Relationship | Source and target IDs, type, scope, validity interval and review status | Preserve direction and limit each claim to its supported context |
| Evidence | Document revision, page or paragraph, exact quotation and reviewer decision | Trace a fact to its source and find affected links when a document changes |

Reuse existing supplier and agreement IDs where possible. Prefer a registration number for identity matching. Similar names can suggest candidates for review. Keep unresolved identities separate. A model may propose an unfamiliar relationship type, and reviewers can map it to an existing type or define its meaning before publication. Recheck dependent links when a source is revised or withdrawn.

### A question that spans several documents

Suppose further reviewed schedules establish the links below for the same date and destination. **Which Nordic Retail Group subsidiaries use DHL, and what are their payment terms?**

```mermaid
flowchart LR
    C["Cedar Denmark"] -->|subsidiary of| N["Nordic Retail Group"]
    E["Elm Sweden"] -->|subsidiary of| N
    B["Birch Norway"] -->|subsidiary of| N
    C -->|uses| D["DHL"]
    E -->|uses| D
    B -->|uses| U["UPS"]
    C -.->|dated lookup| P["30 days"]
    E -.->|dated lookup| Q["45 days"]
```

Follow incoming subsidiary links to the group and incoming carrier links to DHL. The intersection contains **Cedar and Elm**. Run the existing dated payment lookup for each and cite the ownership, carrier and payment sources separately. Birch has only a UPS link in this example. Missing carrier evidence would leave its DHL status unknown.

Today a [Finance exchange](contract_app/models.py) has one supplier. A portfolio query would need an explicit set of authorized suppliers. Resolve that set before traversal, keep each supplier’s evidence separate and limit the answer to the permitted set.

## Phase 3. Find and summarize communities

A community is a group of entities with relatively dense connections. One supplier group might share carriers and freight schedules. Another might share rebate targets. These patterns can suggest questions that a search for a single clause would miss.

For a first experiment, build a graph of approved supplier, carrier and agreement relationships for a specific period and access scope. Test hierarchical Leiden clustering, which can divide larger communities into smaller ones. Check whether generic, highly connected nodes such as a shared currency distort the groups. Keep precise dates, directions and source evidence in the original records.

```mermaid
flowchart TD
    G["Authorized relationships for the period"] --> L["Detect connected communities"]
    L --> A["Suppliers sharing carrier agreements"]
    L --> B["Suppliers sharing rebate schedules"]
    A --> C["Cited freight report"]
    B --> D["Cited rebate report"]
    Q["Portfolio question"] --> R["Find relevant findings across reports"]
    C --> R
    D --> R
    R --> V["Verify findings against underlying records"]
    V --> F["Portfolio answer with sources and coverage"]
```

**During indexing**, generate a short report for each group with its members, supported findings, source IDs, gaps and reporting period. Track the source revisions and access scope. Invalidate affected reports when evidence, group membership or permissions change. Until refreshed, use current eligible sources.

**At question time**, process reports in batches, rank relevant findings and combine them into a cited answer. For “Where do we depend on a single carrier?”, calculate distinct carriers from the underlying records for each group, destination and period. One documented carrier supports the statement “one carrier appears in the reviewed schedules.” A claim of exclusivity requires an explicit clause or verified complete coverage.

## How to evaluate the proposal

Compare the existing dated lookup and reranked search with graph-assisted retrieval on the same records, questions and reader permissions. Keep the [seven-question clause benchmark](evaluation/RESULTS.md) as a regression check. Add cases that require several sources and record which passages each answer must cite.

| Test | Expected outcome |
|---|---|
| June and July invoice pair | Only CL-0701 uses the amendment. Both due dates and clause citations match the handout. |
| [Separate late-fee schedule](evaluation/late-fee-lookup-limit.json) | With a confirmed link to the schedule, retrieve the fee clause. With only a deadline, request review. |
| Two invoices claim one receipt | Surface the competing references and require review before reporting a match. |
| Similar supplier names, different registration numbers | Keep separate entities. An ambiguous alias goes to review. |
| Carrier link limited to Denmark | Exclude it from a Sweden-only query. A missing link leaves the carrier unknown. |
| Withdrawn source or revoked access | Remove the evidence from paths, maps and summaries before answering again. |
| Portfolio with incomplete schedules | Report coverage and distinguish documented carriers from contractual exclusivity. |

Measure required-source recall, citation correctness, appropriate review decisions, response time and cost per question. Record indexing time and report regeneration costs separately. Start with Phase 1 and compare its gains on linked questions against the extra work. Any disclosure of restricted evidence or incorrect date selection blocks rollout.

## Further reading

- [NetworkX tutorial](https://networkx.org/documentation/stable/tutorial.html) covers directed graphs, neighbors and edge attributes.
- [Microsoft GraphRAG indexing](https://microsoft.github.io/graphrag/index/default_dataflow/) describes entity extraction, hierarchical clustering and community reports.
- [Local search](https://microsoft.github.io/graphrag/query/local_search/) and [global search](https://microsoft.github.io/graphrag/query/global_search/) explain how entity-level evidence and portfolio summaries support different questions.
