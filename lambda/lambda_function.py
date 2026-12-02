import hmac
import json
import os
import re

import boto3

sts = boto3.client("sts")
ddb_admin = boto3.client("dynamodb")  # Lambda's own role: can only read verify_codes

ALLOWED_ACTIONS = {"read_profile", "read_transcripts"}
REQUIRED_KEYS = {"customer_id", "verify_code", "actions", "approval"}
ID_RE = re.compile(r"^cust_[0-9]{3}$")


class Refusal(Exception):
    pass


def validate_plan(plan):
    if not isinstance(plan, dict) or set(plan.keys()) != REQUIRED_KEYS:
        raise Refusal("Plan must contain exactly: customer_id, verify_code, actions, approval.")
    if not isinstance(plan["customer_id"], str) or not ID_RE.match(plan["customer_id"]):
        raise Refusal("customer_id must be a single id like cust_001.")
    acts = plan["actions"]
    if not isinstance(acts, list) or not acts or not set(acts) <= ALLOWED_ACTIONS:
        raise Refusal("actions must be a non-empty list from: read_profile, read_transcripts.")


def check_identity(cid, code):
    r = ddb_admin.get_item(TableName=os.environ["CODES_TABLE"], Key={"customer_id": {"S": cid}})
    stored = r.get("Item", {}).get("code", {}).get("S")
    if not stored or not isinstance(code, str) or not hmac.compare_digest(stored, code):
        raise Refusal("Identity verification failed.")


def check_approval(approval):
    if not isinstance(approval, str) or not hmac.compare_digest(approval, os.environ["APPROVAL_PHRASE"]):
        raise Refusal("Plan not approved by a human.")


def scoped_clients(cid, actions):
    stmts = []
    if "read_profile" in actions:
        stmts.append({"Effect": "Allow", "Action": ["dynamodb:GetItem"],
                      "Resource": os.environ["CUSTOMERS_TABLE_ARN"],
                      "Condition": {"ForAllValues:StringEquals": {"dynamodb:LeadingKeys": [cid]}}})
    if "read_transcripts" in actions:
        b = os.environ["BUCKET"]
        stmts.append({"Effect": "Allow", "Action": ["s3:GetObject"],
                      "Resource": f"arn:aws:s3:::{b}/transcripts/{cid}/*"})
        stmts.append({"Effect": "Allow", "Action": ["s3:ListBucket"],
                      "Resource": f"arn:aws:s3:::{b}",
                      "Condition": {"StringLike": {"s3:prefix": [f"transcripts/{cid}/*"]}}})
    policy = {"Version": "2012-10-17", "Statement": stmts}
    c = sts.assume_role(RoleArn=os.environ["SCOPED_ROLE_ARN"],
                        RoleSessionName=f"export-{cid}", Policy=json.dumps(policy),
                        DurationSeconds=900)["Credentials"]
    kw = dict(aws_access_key_id=c["AccessKeyId"], aws_secret_access_key=c["SecretAccessKey"],
              aws_session_token=c["SessionToken"])
    return boto3.client("dynamodb", **kw), boto3.client("s3", **kw), policy


def run(plan):
    validate_plan(plan)
    cid = plan["customer_id"]
    check_identity(cid, plan["verify_code"])
    check_approval(plan["approval"])
    ddb, s3, policy = scoped_clients(cid, plan["actions"])
    out = {"customer_id": cid, "session_policy": policy}
    if "read_profile" in plan["actions"]:
        item = ddb.get_item(TableName=os.environ["CUSTOMERS_TABLE"],
                            Key={"customer_id": {"S": cid}}).get("Item", {})
        out["profile"] = {k: v["S"] for k, v in item.items()}
    if "read_transcripts" in plan["actions"]:
        bucket = os.environ["BUCKET"]
        prefix = f"transcripts/{cid}/"
        keys = [o["Key"] for o in s3.list_objects_v2(Bucket=bucket, Prefix=prefix).get("Contents", [])]
        out["transcripts"] = {k: s3.get_object(Bucket=bucket, Key=k)["Body"].read().decode() for k in keys}
    return out


def _plan_from_agent_event(event):
    params = {p["name"]: p["value"] for p in event.get("parameters", [])}
    raw = params.get("actions", "")
    params["actions"] = [a.strip().strip('"\'') for a in raw.strip("[]").split(",") if a.strip()]
    return params


def _handle(plan):
    try:
        return {"status": "ok", **run(plan)}
    except Refusal as e:
        return {"status": "refused", "reason": str(e)}
    except Exception as e:  # IAM AccessDenied etc. land here; log it, return a generic error
        print("ERROR", type(e).__name__, str(e))
        return {"status": "error", "reason": type(e).__name__}


def lambda_handler(event, context):
    if "actionGroup" in event:  # called by a Bedrock agent
        result = _handle(_plan_from_agent_event(event))
        return {"messageVersion": "1.0", "response": {
            "actionGroup": event["actionGroup"], "function": event["function"],
            "functionResponse": {"responseBody": {"TEXT": {"body": json.dumps(result)}}}}}
    return _handle(event)  # direct call (tests, replay, and the AgentCore gateway)
