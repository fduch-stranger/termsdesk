"""Verify HTTPS, both course roles, document indexing, a sourced answer and a missing-term review."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import httpx

ROOT = Path(__file__).resolve().parents[1]


def login(base, role):
    credentials = json.loads((ROOT / "private/deployment/accounts.json").read_text())
    name = "course-" + role
    client = httpx.Client(base_url=base, follow_redirects=True, timeout=100)
    client.get("/login/").raise_for_status()
    response = client.post("/login/", headers={"Origin": base}, data={
        "csrfmiddlewaretoken": client.cookies["csrftoken"], "username": name, "password": credentials[name]})
    response.raise_for_status()
    if "sessionid" not in client.cookies or "/login/" in response.url.path:
        raise RuntimeError(f"Unable to authenticate the course {role}")
    client.headers.update({"Origin": base, "X-CSRFToken": client.cookies["csrftoken"]})
    return client


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    args = parser.parse_args()
    base = args.url.rstrip("/")
    # The credentials file belongs only to the project host. Check the course address against the account inventory.
    import boto3
    from provision import NAME, REGION, ACCOUNT
    session = boto3.Session(profile_name="termsdesk", region_name=REGION)
    if session.client("sts").get_caller_identity()["Account"] != ACCOUNT:
        raise SystemExit("Set TERMSDESK_AWS_ACCOUNT_ID and select the matching AWS account.")
    addresses = session.client("ec2").describe_addresses(Filters=[{"Name": "tag:Project", "Values": [NAME]}])["Addresses"]
    if base not in {"https://" + a["PublicIp"] for a in addresses}:
        raise SystemExit("Supply the HTTPS origin of the course deployment.")
    with httpx.Client(base_url=base) as anonymous:
        assert anonymous.get("/health/ready/").json() == {"status": "ready"}
        assert anonymous.get("/api/v1/agreements").status_code == 401
        module = anonymous.head("/static/contracts/vendor/pdfjs/build/pdf.mjs")
        assert module.status_code == 200 and "javascript" in module.headers["content-type"]
    with closing(login(base, "reviewer")) as reviewer, closing(login(base, "reader")) as reader:
        # Date precedes the July amendment. The check remains valid after the demo publishes it.
        data = reader.get("/api/v1/agreements").json()
        records = data["items"]
        master = next(a for a in records if "CED-M" in a["title"])
        assert all("EXT-M" not in a["title"] for a in records)
        sample = ROOT / "samples/CED-M.pdf"
        repeated = reviewer.post("/api/v1/documents/upload", files={"document": (sample.name, sample.read_bytes())})
        repeated.raise_for_status()
        assert repeated.json()["duplicate"]
        doc_id = repeated.json()["document_id"]
        url = f"/api/v1/documents/{doc_id}/knowledge/metadata.json"
        metadata = reviewer.get(url).json()
        assert metadata["status"] == "ready" and "payment" in metadata["tags"]
        assert reader.get(url).status_code == 403
        results = []
        for question in ("When does Jensen pay Carl Lund Textiles ApS?", "What late-payment penalty applies under the supplier agreement?"):
            response = reader.post("/api/v1/finance/questions", json={
                "supplier": master["supplier_id"], "as_of": "2027-06-30", "question": question})
            response.raise_for_status()
            results.append(response.json())
        paid, missing = results
        assert paid["status"] == "answered" and "45" in paid["answer"] and paid["sources"]
        assert reader.get(paid["sources"][0]["url"]).status_code == 200
        assert missing["status"] == "review" and not missing["sources"]
        match = reader.post("/api/v1/finance/questions", json={
            "supplier": master["supplier_id"], "as_of": "2027-07-01",
            "question": "Match July invoice CL-0701 to its purchase order and goods receipt. How much should we pay and when?"})
        match.raise_for_status()
        result = match.json()
        assert result["status"] == "answered" and "DKK 2,000.00" in result["answer"] and "31 July 2027" in result["answer"]
        expected = ["transactions/CL-0701-invoice.pdf", "transactions/JR-271701-purchase-order.pdf",
                    "transactions/GR-270701-04-goods-receipt.pdf", "CED-A.docx"]
        for source, filename in zip(result["sources"], expected, strict=True):
            reader.get(source["url"]).raise_for_status()
            original = reader.get(f"/api/v1/documents/{source['document']}/content")
            original.raise_for_status()
            assert original.content == (ROOT / "samples" / filename).read_bytes()
        print("Verified hosted invoice match, amount, due date and four original documents.", result["request_id"])
        print("Verified HTTPS readiness, role isolation, duplicate admission, labels, citation, payment and missing clause.")
        print("Payment request", paid["request_id"], "review request", missing["request_id"])


if __name__ == "__main__":
    main()
