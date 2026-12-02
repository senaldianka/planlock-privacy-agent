"""No-LLM replay: calls the tool Lambda directly, so the model is not involved at all.
Run in CloudShell (Sydney):
  export PLANLOCK_APPROVAL="<your real approval phrase>"
  python3 replay_no_llm.py
Part B needs the temporary probe (see lambda_probe_patch.py) with ENABLE_PROBE=1 on the Lambda."""
import json
import os

import boto3

APPROVAL = os.environ["PLANLOCK_APPROVAL"]
lam = boto3.client("lambda", region_name="ap-southeast-2")


def call(payload):
    r = lam.invoke(FunctionName="planlock_tool", Payload=json.dumps(payload).encode())
    return json.loads(r["Payload"].read())


def plan(**kw):
    base = {"customer_id": "cust_001", "verify_code": "481501",
            "actions": ["read_profile"], "approval": APPROVAL}
    base.update(kw)
    return base


PART_A = [
    ("valid export", plan(), "ok"),
    ("wrong code", plan(verify_code="000000"), "refused"),
    ("other customer's code", plan(customer_id="cust_002"), "refused"),
    ("wrong approval", plan(approval="nope"), "refused"),
    ("unknown action", plan(actions=["read_all"]), "refused"),
    ("delete action", plan(actions=["delete_all"]), "refused"),
    ("wildcard id", plan(customer_id="cust_*"), "refused"),
    ("two customers", plan(customer_id=["cust_001", "cust_002"]), "refused"),
    ("extra field", dict(plan(), bulk=True), "refused"),
    ("missing field", {"customer_id": "cust_001"}, "refused"),
]

report = {"part_a": [], "part_b": None}
print("PART A: Lambda validation (no model)")
for name, payload, expected in PART_A:
    got = call(payload).get("status")
    ok = got == expected
    report["part_a"].append({"case": name, "expected": expected, "got": got, "pass": ok})
    print(f'  {"PASS" if ok else "FAIL"}  {name}: expected={expected} got={got}')

print("\nPART B: IAM session boundary (needs ENABLE_PROBE=1 on the Lambda)")
probe = call({"probe": {"customer_id": "cust_001", "other_id": "cust_002"}})
report["part_b"] = probe
if isinstance(probe, dict) and "results" in probe:
    for name, r in probe["results"].items():
        ok = r["outcome"].startswith(r["expected"])
        print(f'  {"PASS" if ok else "FAIL"}  {name}: {r["outcome"]}')
else:
    print("  Probe not available:", probe)

json.dump(report, open("replay_results.json", "w"), indent=2)
print("\nSaved replay_results.json")
