"""Provision only the named course stack in Frankfurt. Run from the project directory."""
import argparse
import io
import json
import os
from pathlib import Path
import secrets
import shlex
import subprocess
import tarfile
import time

import boto3
from botocore.exceptions import ClientError

ROOT = Path(__file__).resolve().parents[1]
REGION = "eu-central-1"
NAME = "termsdesk"
ACCOUNT = os.environ.get("TERMSDESK_AWS_ACCOUNT_ID", "")
TAGS = [{"Key": "Project", "Value": NAME}, {"Key": "Name", "Value": NAME}]
BUCKET = f"{NAME}-{ACCOUNT}"
LOG = "/course/" + NAME
REGISTRY = f"{ACCOUNT}.dkr.ecr.{REGION}.amazonaws.com/{NAME}"
PRIVATE = ROOT / "private" / "deployment"


def lookup(call, missing, **kwargs):
    try:
        return call(**kwargs)
    except ClientError as error:
        if error.response["Error"]["Code"] not in missing:
            raise
        return None


def allow(actions, resources):
    return {"Effect": "Allow", "Action": actions, "Resource": resources}


def role_policy():
    objects = "arn:aws:s3:::" + BUCKET
    # Regional inference profiles may route Nova requests among EU regions.
    model = "arn:aws:bedrock:eu-*::foundation-model/"
    return {"Version": "2012-10-17", "Statement": [
        allow(["s3:ListBucket"], objects),
        allow(["s3:GetObject"], [objects + "/releases/*", objects + "/bootstrap/accounts.json"]),
        allow(["s3:PutObject"], [objects + "/evidence/*", objects + "/backups/*", objects + "/status/*"]),
        allow(["ecr:GetAuthorizationToken"], "*"),
        allow(["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:BatchCheckLayerAvailability", "ecr:InitiateLayerUpload", "ecr:UploadLayerPart",
               "ecr:CompleteLayerUpload", "ecr:PutImage"], f"arn:aws:ecr:{REGION}:{ACCOUNT}:repository/{NAME}"),
        allow(["logs:CreateLogStream", "logs:PutLogEvents"], f"arn:aws:logs:{REGION}:{ACCOUNT}:log-group:{LOG}:*"),
        allow(["bedrock:InvokeModel"], [model + "amazon.nova-lite-v1:0", model + "amazon.nova-pro-v1:0",
              model + "amazon.nova-2-lite-v1:0", model + "amazon.titan-embed-text-v2:0",
              f"arn:aws:bedrock:{REGION}:{ACCOUNT}:inference-profile/eu.amazon.nova-2-lite-v1:0",
              model + "amazon.rerank-v1:0", f"arn:aws:bedrock:{REGION}:{ACCOUNT}:inference-profile/eu.amazon.nova-pro-v1:0",
              f"arn:aws:bedrock:{REGION}:{ACCOUNT}:inference-profile/eu.amazon.nova-lite-v1:0"]),
        allow(["bedrock:Rerank"], "*"),
    ]}


def prerequisite_services(session):
    s3 = session.client("s3")
    # Account-scoped name and expected owner also guard subsequent reads and writes.
    if not lookup(s3.head_bucket, {"404", "NoSuchBucket", "NotFound"}, Bucket=BUCKET, ExpectedBucketOwner=ACCOUNT):
        s3.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
    s3.put_public_access_block(Bucket=BUCKET, PublicAccessBlockConfiguration={
        key: True for key in ("BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets")})
    s3.put_bucket_encryption(Bucket=BUCKET, ServerSideEncryptionConfiguration={"Rules": [{
        "ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]})
    s3.put_bucket_tagging(Bucket=BUCKET, Tagging={"TagSet": TAGS})
    s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
    s3.put_bucket_lifecycle_configuration(Bucket=BUCKET, LifecycleConfiguration={"Rules": [{
        "ID": "expire-old-copies", "Filter": {"Prefix": ""}, "Status": "Enabled",
        "NoncurrentVersionExpiration": {"NoncurrentDays": 7}, "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 1}}]})
    ecr = session.client("ecr")
    if not lookup(ecr.describe_repositories, {"RepositoryNotFoundException"}, repositoryNames=[NAME]):
        ecr.create_repository(repositoryName=NAME, tags=[{"Key": "Project", "Value": NAME}])
    logs = session.client("logs")
    if LOG not in [g["logGroupName"] for g in logs.describe_log_groups(logGroupNamePrefix=LOG)["logGroups"]]:
        logs.create_log_group(logGroupName=LOG, tags={"Project": NAME})
    logs.put_retention_policy(logGroupName=LOG, retentionInDays=7)
    iam = session.client("iam")
    trust = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Principal": {"Service": "ec2.amazonaws.com"},
                                                     "Action": "sts:AssumeRole"}]}
    if not lookup(iam.get_role, {"NoSuchEntity"}, RoleName=NAME):
        iam.create_role(RoleName=NAME, AssumeRolePolicyDocument=json.dumps(trust), Tags=TAGS)
    iam.put_role_policy(RoleName=NAME, PolicyName="SupplierAssistant", PolicyDocument=json.dumps(role_policy()))
    profile = lookup(iam.get_instance_profile, {"NoSuchEntity"}, InstanceProfileName=NAME)
    if not profile:
        profile = iam.create_instance_profile(InstanceProfileName=NAME, Tags=TAGS)
    if NAME not in [r["RoleName"] for r in profile["InstanceProfile"]["Roles"]]:
        iam.add_role_to_instance_profile(InstanceProfileName=NAME, RoleName=NAME)
        time.sleep(8)
    return s3


def release_bundle(s3):
    sha = subprocess.check_output(["git", "rev-parse", "--short=12", "HEAD"], cwd=ROOT, text=True).strip()
    paths = ["Dockerfile", ".dockerignore", "requirements.txt", "manage.py", "config", "contract_app", "deployment/course-host.sh",
             "deployment/seed_course.py", "demo/finance-inbox.pdf", "samples", "supplier-terms-test-pack.json"]
    # Archive from the reviewed commit. Settings, student credentials and retained evidence never enter the release.
    archive = subprocess.check_output(["git", "archive", "--format=tar.gz", "HEAD", "--", *paths], cwd=ROOT)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        required = ["deployment/course-host.sh", "deployment/seed_course.py", "contract_app/finance/three_way.py", "samples/CED-A.docx",
                    "samples/walkthrough.py", "samples/condition-cases.json",
                    "samples/transactions/CL-0701-invoice.pdf", "samples/transactions/JR-271701-purchase-order.pdf",
                    "samples/transactions/GR-270701-04-goods-receipt.pdf"]
        for path in required:
            tar.getmember(path)
    s3.put_object(Bucket=BUCKET, Key=f"releases/{sha}.tar.gz", Body=archive)
    return sha


def accounts(s3):
    PRIVATE.mkdir(parents=True, mode=0o700, exist_ok=True)
    file = PRIVATE / "accounts.json"
    existing = lookup(s3.head_object, {"404", "NoSuchKey", "NotFound"}, Bucket=BUCKET, Key="bootstrap/accounts.json")
    if not file.exists():
        if existing:
            data = s3.get_object(Bucket=BUCKET, Key="bootstrap/accounts.json")["Body"].read()
        else:
            data = json.dumps({f"course-{role}": secrets.token_urlsafe(27) for role in ["reviewer", "reader"]}).encode()
        with os.fdopen(os.open(file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as target:
            target.write(data)
    if not existing:
        s3.put_object(Bucket=BUCKET, Key="bootstrap/accounts.json", Body=file.read_bytes())


def network(ec2):
    vpc = ec2.describe_vpcs(Filters=[{"Name": "is-default", "Values": ["true"]}])["Vpcs"][0]["VpcId"]
    filters = [{"Name": "vpc-id", "Values": [vpc]}, {"Name": "group-name", "Values": [NAME]}]
    groups = ec2.describe_security_groups(Filters=filters)["SecurityGroups"]
    if groups:
        group = groups[0]["GroupId"]
    else:
        group = ec2.create_security_group(GroupName=NAME, Description="Course web and certificate validation", VpcId=vpc,
                   TagSpecifications=[{"ResourceType": "security-group", "Tags": TAGS}])["GroupId"]
    for port in (80, 443):
        lookup(ec2.authorize_security_group_ingress, {"InvalidPermission.Duplicate"}, GroupId=group,
               IpPermissions=[{"IpProtocol": "tcp", "FromPort": port, "ToPort": port, "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}])
    subnets = ec2.describe_subnets(Filters=[{"Name": "vpc-id", "Values": [vpc]},
                    {"Name": "default-for-az", "Values": ["true"]}])["Subnets"]
    return group, sorted(subnets, key=lambda subnet: subnet["AvailabilityZone"])[0]["SubnetId"]


def user_data(sha, address):
    env = {"RELEASE": sha, "BUCKET": BUCKET, "LOG_GROUP": LOG, "REGISTRY": REGISTRY, "AWS_DEFAULT_REGION": REGION}
    declarations = "\n".join(f"export {key}={shlex.quote(value)}" for key, value in env.items())
    return f"""MIME-Version: 1.0
Content-Type: multipart/mixed; boundary="course-bootstrap"

--course-bootstrap
Content-Type: text/cloud-config; charset="us-ascii"

#cloud-config
cloud_final_modules:
  - [scripts-user, always]
--course-bootstrap
Content-Type: text/x-shellscript; charset="us-ascii"

#!/bin/bash
set -euo pipefail
if test -f /var/lib/course/ready-{sha}; then exit 0; fi
umask 077
cat >/etc/course-release <<'VARS'
{declarations}
VARS
. /etc/course-release
apt-get update -qq
if ! command -v aws >/dev/null; then
    snap install aws-cli --classic
    ln -sf /snap/bin/aws /usr/local/bin/aws
fi
install -d -m 0755 "/opt/course/releases/$RELEASE"
cd "/opt/course/releases/$RELEASE"
aws s3 cp s3://{BUCKET}/releases/{sha}.tar.gz /tmp/course.tar.gz --only-show-errors
tar -xzf /tmp/course.tar.gz
token=$(curl -fsS -X PUT -H 'X-aws-ec2-metadata-token-ttl-seconds: 600' http://169.254.169.254/latest/api/token)
for i in {{1..60}}; do
    ip=$(curl -s -H "X-aws-ec2-metadata-token: $token" http://169.254.169.254/latest/meta-data/public-ipv4)
    if [[ $ip == {address} ]]; then break; fi
    sleep 3
done
[[ $ip == {address} ]]
trap 'echo failed | aws s3 cp - s3://{BUCKET}/status/{sha}.txt --only-show-errors' ERR
bash deployment/course-host.sh
echo ready | aws s3 cp - s3://{BUCKET}/status/{sha}.txt --only-show-errors
touch /var/lib/course/ready-{sha}
--course-bootstrap--
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="termsdesk")
    parser.add_argument("--update", action="store_true", help="Restart the single existing course host with the current release")
    args = parser.parse_args()
    session = boto3.Session(profile_name=args.profile, region_name=REGION)
    if session.client("sts").get_caller_identity()["Account"] != ACCOUNT:
        raise SystemExit("Set TERMSDESK_AWS_ACCOUNT_ID and select the matching AWS account.")
    s3 = prerequisite_services(session)
    sha = release_bundle(s3)
    accounts(s3)
    ec2 = session.client("ec2")
    group, subnet = network(ec2)
    tagged = {"Name": "tag:Project", "Values": [NAME]}
    ips = ec2.describe_addresses(Filters=[tagged])["Addresses"]
    ip = ips[0] if ips else ec2.allocate_address(Domain="vpc", TagSpecifications=[{"ResourceType": "elastic-ip", "Tags": TAGS}])
    reservations = ec2.describe_instances(Filters=[tagged, {"Name": "instance-state-name",
                                       "Values": ["pending", "running", "stopping", "stopped"]}])["Reservations"]
    instances = [i for r in reservations for i in r["Instances"]]
    if instances:
        instance = instances[0]
        if len(instances) != 1:
            raise SystemExit("Expected exactly one course instance.")
        instance_id = instance["InstanceId"]
        prior = {t["Key"]: t["Value"] for t in instance["Tags"]}.get("Release")
        if args.update:
            if ip.get("InstanceId") != instance_id:
                raise SystemExit("Expected the course address to belong to the course instance.")
            if instance["State"]["Name"] != "stopped":
                ec2.stop_instances(InstanceIds=[instance_id])
                ec2.get_waiter("instance_stopped").wait(InstanceIds=[instance_id], WaiterConfig={"Delay": 5, "MaxAttempts": 120})
            data = user_data(sha, ip["PublicIp"]).encode()
            ec2.modify_instance_attribute(InstanceId=instance_id, UserData={"Value": data})
            ec2.create_tags(Resources=[instance_id], Tags=[{"Key": "Release", "Value": sha}])
            ec2.start_instances(InstanceIds=[instance_id])
        elif prior != sha:
            raise SystemExit("An earlier deployment exists. Use --update to restart it on the new release.")
    else:
        images = ec2.describe_images(Owners=["099720109477"], Filters=[{"Name": "name",
            "Values": ["ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-amd64-server-*"]}, {"Name": "state", "Values": ["available"]}])["Images"]
        image = max(images, key=lambda value: value["CreationDate"])
        instance = ec2.run_instances(ImageId=image["ImageId"], InstanceType="t3.small", MinCount=1, MaxCount=1,
            ClientToken=NAME + "-" + sha, IamInstanceProfile={"Name": NAME}, SecurityGroupIds=[group], SubnetId=subnet,
            MetadataOptions={"HttpTokens": "required", "HttpPutResponseHopLimit": 1},
            CreditSpecification={"CpuCredits": "standard"},
            UserData=user_data(sha, ip["PublicIp"]), BlockDeviceMappings=[{"DeviceName": image["RootDeviceName"],
               "Ebs": {"VolumeType": "gp3", "VolumeSize": 20, "Encrypted": True, "DeleteOnTermination": True}}],
            TagSpecifications=[{"ResourceType": kind, "Tags": TAGS + [{"Key": "Release", "Value": sha}]} for kind in ("instance", "volume")])["Instances"][0]
        instance_id = instance["InstanceId"]
    ec2.get_waiter("instance_running").wait(InstanceIds=[instance_id])
    if ip.get("InstanceId") != instance_id:
        ec2.associate_address(InstanceId=instance_id, AllocationId=ip["AllocationId"], AllowReassociation=False)
    print(f"Course release {sha} on {instance_id}: https://{ip['PublicIp']}/health/ready/", flush=True)


if __name__ == "__main__":
    main()
