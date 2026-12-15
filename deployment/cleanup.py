"""Inventory by default. Explicit --delete removes the named course stack, including its private backups."""
import argparse

import boto3
from provision import ACCOUNT, BUCKET, LOG, NAME, REGION, lookup


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--delete", action="store_true")
    parser.add_argument("--profile", default="termsdesk")
    args = parser.parse_args()
    session = boto3.Session(profile_name=args.profile, region_name=REGION)
    if session.client("sts").get_caller_identity()["Account"] != ACCOUNT:
        raise SystemExit("Set TERMSDESK_AWS_ACCOUNT_ID and select the matching AWS account.")
    ec2 = session.client("ec2")
    tagged = {"Name": "tag:Project", "Values": [NAME]}
    reservations = ec2.describe_instances(Filters=[tagged, {"Name": "instance-state-name",
        "Values": ["pending", "running", "stopping", "stopped", "shutting-down"]}])["Reservations"]
    instances = [i["InstanceId"] for r in reservations for i in r["Instances"]]
    addresses = ec2.describe_addresses(Filters=[tagged])["Addresses"]
    groups = ec2.describe_security_groups(Filters=[tagged, {"Name": "group-name", "Values": [NAME]}])["SecurityGroups"]
    volumes = ec2.describe_volumes(Filters=[tagged])["Volumes"]
    iam, logs, ecr, s3 = [session.client(service) for service in ("iam", "logs", "ecr", "s3")]
    profile = lookup(iam.get_instance_profile, {"NoSuchEntity"}, InstanceProfileName=NAME)
    role = lookup(iam.get_role, {"NoSuchEntity"}, RoleName=NAME)
    repo = lookup(ecr.describe_repositories, {"RepositoryNotFoundException"}, repositoryNames=[NAME])
    log_exists = any(g["logGroupName"] == LOG for g in logs.describe_log_groups(logGroupNamePrefix=LOG)["logGroups"])
    bucket = lookup(s3.head_bucket, {"404", "NoSuchBucket", "NotFound"}, Bucket=BUCKET, ExpectedBucketOwner=ACCOUNT)
    print("Instances", instances, "addresses", [ip["PublicIp"] for ip in addresses],
          "groups", [g["GroupId"] for g in groups], "volumes", [v["VolumeId"] for v in volumes])
    print("Present resources", [name for name, present in [(BUCKET, bucket), (LOG, log_exists),
          ("ECR " + NAME, repo), ("IAM role " + NAME, role), ("Instance profile " + NAME, profile)] if present])
    if not args.delete:
        return
    if instances:
        ec2.terminate_instances(InstanceIds=instances)
        ec2.get_waiter("instance_terminated").wait(InstanceIds=instances)
    for ip in addresses:
        if ip.get("InstanceId") and ip["InstanceId"] not in instances:
            raise RuntimeError("The course IP is attached to a different instance.")
        ec2.release_address(AllocationId=ip["AllocationId"])
    for group in groups:
        ec2.delete_security_group(GroupId=group["GroupId"])
    if repo:
        ecr.delete_repository(repositoryName=NAME, force=True)
    if log_exists:
        logs.delete_log_group(logGroupName=LOG)
    if profile:
        if any(r["RoleName"] == NAME for r in profile["InstanceProfile"]["Roles"]):
            iam.remove_role_from_instance_profile(InstanceProfileName=NAME, RoleName=NAME)
        iam.delete_instance_profile(InstanceProfileName=NAME)
    if role:
        lookup(iam.delete_role_policy, {"NoSuchEntity"}, RoleName=NAME, PolicyName="SupplierAssistant")
        iam.delete_role(RoleName=NAME)
    if bucket:
        tags = s3.get_bucket_tagging(Bucket=BUCKET, ExpectedBucketOwner=ACCOUNT)["TagSet"]
        if {"Key": "Project", "Value": NAME} not in tags:
            raise RuntimeError("Project tag missing on course bucket.")
        while True:
            page = s3.list_object_versions(Bucket=BUCKET, MaxKeys=500, ExpectedBucketOwner=ACCOUNT)
            objects = [{"Key": obj["Key"], "VersionId": obj["VersionId"]} for group in ("Versions", "DeleteMarkers")
                       for obj in page.get(group, [])]
            if not objects:
                break
            result = s3.delete_objects(Bucket=BUCKET, Delete={"Objects": objects}, ExpectedBucketOwner=ACCOUNT)
            if result.get("Errors"):
                raise RuntimeError("Unable to remove all course object versions.")
        s3.delete_bucket(Bucket=BUCKET, ExpectedBucketOwner=ACCOUNT)
    print("Cleanup finished. Run inventory again to verify.")


if __name__ == "__main__":
    main()
