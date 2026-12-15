# Deploy TermsDesk in Frankfurt

The course deployment runs the web application and indexing worker on one EC2 instance. PostgreSQL and the evidence directory use its encrypted gp3 volume. A 15-minute backup copies evidence and a PostgreSQL dump to the private, versioned S3 bucket. A single host keeps the classroom deployment small and means host maintenance takes the application offline. The restore point is the most recent successful backup.

![Runtime architecture of the course deployment](architecture.png)

A reviewer uploads an agreement and checks the proposed terms against its original pages. Publication records a dated snapshot. Finance selects its supplier and date before asking a question. The backend filters the approved snapshot by workspace and date first. The model then receives eligible quotations from the dated lookup or semantic search. The source link opens the original PDF or Word paragraph preview. PostgreSQL also stores the text hashes, cached vectors, conversation state and request traces.

## Deploy or update

Use a dedicated AWS account with a local profile named `termsdesk` in Frankfurt and the Python environment described in the main README. Commit the release first. Set `TERMSDESK_AWS_ACCOUNT_ID` to your intended 12-digit account number in the shell before provisioning, testing or cleaning up. Each script checks the caller against that value. The deployment script packages an allowlist from that Git commit and uploads it to the private release bucket.

```sh
.venv/bin/python deployment/provision.py
.venv/bin/python deployment/cleanup.py
```

The first command provisions the infrastructure and prints the HTTPS readiness URL. The second command inventories the project's resources. A running EC2 instance still has to build the image, seed the fictional agreements and start the web service. Confirm the readiness response and sign in as both roles. The generated user credentials are available in the local ignored file `private/deployment/accounts.json`. Share them separately with the intended evaluator.

To deploy a new committed release to the existing host, run `.venv/bin/python deployment/provision.py --update`. This replaces the assignment on the dedicated instance and keeps its public address. Each release starts with a fresh course database and evidence directory containing the published July amendment and all three purchasing records. Signing in uses the same course accounts. The role used by the app can invoke the course Bedrock models, publish its own image, write backups and send logs to its own CloudWatch group. IAM authentication uses instance metadata version 2. Secrets remain outside the repo. PostgreSQL and Gunicorn listen on loopback. HTTPS uses a renewable short-lived IP certificate. Port 80 serves the certificate challenge and redirects other requests to HTTPS. [Certificate issuance and renewal](https://letsencrypt.org/2026/03/11/shorter-certs-certbot)

The hosted smoke check uses HTTPX. Run it with the HTTPS origin printed by the deploy command. It verifies both roles, duplicate admission, labels, a sourced payment answer with a working preview, a missing-term review and the July invoice match with all four original documents. It checks the origin against the course account before sending credentials.

```sh
.venv/bin/python -m pip install httpx==0.28.1
.venv/bin/python deployment/smoke.py https://COURSE_IP
```

## Operations, costs and cleanup

The log group is `/course/termsdesk` with seven-day retention. The web and worker have separate streams. Search the web stream for a Finance request ID to correlate the tool, timing, token counts, fallback and estimated inference cost. The request trace excludes the user's question and the document text. Check the EC2 console output for bootstrap failures, the S3 `status/` prefix for the result of release setup, and `backups/supplier_terms.dump` for the latest database backup. A reader must be signed in to access any agreement or evidence.

At 730 hours per month the Linux t3.small costs about $17.52 and its public IPv4 address about $3.65. Allow roughly another $2 for the 20 GiB gp3 volume, giving a **planning estimate of $23/month** before S3, ECR, CloudWatch, transfer, tax and model usage. Storage and model cost depend on the documents and traffic. Stopping EC2 stops its compute charge while disk and address charges continue. [Frankfurt compute rate](https://cloud.cloudquell.com/aws/ec2/t3.small/eu-central-1/) · [AWS IPv4 pricing](https://aws.amazon.com/vpc/pricing/) · [EBS pricing](https://aws.amazon.com/ebs/pricing/)

When finished, inventory the stack, then run `.venv/bin/python deployment/cleanup.py --delete` to remove it. Deletion terminates the dedicated instance, releases its address, removes its security group, image repository, log group, role and instance profile, and deletes the private bucket including object versions and backups. Run the inventory command again to check the result. The default VPC and unrelated resources are outside the cleanup scope.
