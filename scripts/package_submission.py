"""Build the TermsDesk ZIP from the committed source and demo."""
from hashlib import sha256
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "submission"
# Git resolves these paths at HEAD. An unrelated tracked file at the project root
# or a new evaluation experiment does not become part of a hand-in automatically.
CONTENTS = (
    "README.md", "GRAPHRAG.md", "LICENSE", "PROJECT-SCOPE.md", ".gitattributes", "scripts/package_submission.py",
    "requirements.txt", "manage.py", "pytest.ini", ".gitignore", ".dockerignore", "Dockerfile",
    "config", "contract_app", "tests", "samples", "demo", "deployment",
    "supplier-terms-test-pack.json", "scripts/dev_setup.py", "scripts/finance_demo.py",
    "evaluation/RESULTS.md", "evaluation/ingestion.md", "evaluation/report.py",
    "evaluation/test_live.py", "evaluation/test_late_fee.py", "evaluation/test_question_meaning.py", "evaluation/test_purchase_layouts.py",
    "evaluation/results-late-fee",
    "evaluation/ranking/retrieval.json", "evaluation/hosted-agent-demo.json",
    "evaluation/late-fee-lookup-limit.json", "evaluation/three-way-match.json",
)


def main():
    OUT.mkdir(exist_ok=True)
    result = OUT / "termsdesk.zip"
    with TemporaryDirectory(dir=OUT) as directory:
        pending = Path(directory) / result.name
        subprocess.run(["git", "archive", "--format=zip", "--prefix=termsdesk/", "-o",
                        str(pending), "HEAD", "--", *CONTENTS], cwd=ROOT, check=True)
        with ZipFile(pending) as archive:
            if corrupt := archive.testzip():
                raise ValueError(f"Corrupt ZIP entry: {corrupt}")
            for name in archive.namelist():
                path = Path(name)
                if (set(path.parts) & {"private", ".git", ".venv", "__pycache__", "submission"}
                        or path.name in {".env", "accounts.json", "runtime.json", "demo-logins.json"}
                        or path.suffix in {".pem", ".key", ".pyc"}):
                    raise ValueError(f"Unexpected private or generated file: {name}")
        pending.replace(result)
    digest = sha256(result.read_bytes()).hexdigest()
    result.with_suffix(".zip.sha256").write_text(f"{digest}  {result.name}\n")
    print(f"{result}\nSHA-256 {digest}")


if __name__ == "__main__":
    main()
