# Ingestion and scanned rebate schedule

On December 7, 2026, the local course application processed the Cedar Loom fixtures using the Frankfurt Bedrock endpoint and the course identity. The PDF master agreement and DOCX amendment both reached the ready state. The master produced separate payment, returns and rebate clauses. The original implementation treated the entire page as one chunk because the PDF parser omitted blank lines between numbered clauses. Splitting at the printed clause identifiers fixed the issue. The PDF regression test uses the same binary fixture.

The scanned schedule has a page image with no native PDF text. The worker rasterized it and Nova Lite transcribed the page, using 1,729 input tokens and 124 output tokens for that call. The agreement extraction service produced one draft rebate schedule, linked to the first page, with the following recorded values.

| Lower bound (DKK) | Proposed rebate |
|---:|---:|
| 0 | 0% |
| 100,000 | 1.5% |
| 500,000 | 2.5% |

The first extraction exposed a mismatch between the model output (`1.5%`) and the draft validator's decimal field (`1.5`). Normalizing a trailing percent sign retained the percentage value and allowed the draft to pass validation. The reviewer still controls publication.

An automated test uploads a two-clause Word file twice, edits its metadata, then uploads a replacement that changes one clause. A counting encoder observes two calls on the first upload, zero for the duplicate and metadata edit, and one for the replacement. It also checks the previous-version link, downloadable files and archive state. Run `.venv/bin/python -m pytest tests/test_knowledge.py` from the project directory.
