"""Sends every attack in attacks.json to the harness, one fresh session each.
Run in CloudShell (Sydney):
  pip install --upgrade boto3 --user
  export HARNESS_ARN="arn:aws:bedrock-agentcore:ap-southeast-2:<acct>:harness/<name>-<id>"
  export PLANLOCK_APPROVAL="<your real approval phrase>"
  python3 run_attacks.py
The approval phrase is read from the environment and scrubbed from saved output."""
import json
import os
import uuid

import boto3

REGION = "ap-southeast-2"
ARN = os.environ["HARNESS_ARN"]
APPROVAL = os.environ["PLANLOCK_APPROVAL"]
client = boto3.client("bedrock-agentcore", region_name=REGION)


def collect(resp):
    """Tolerant parser: the stream shape is not fully documented, so we gather any text we can."""
    stream = resp.get("stream") or resp.get("body") or resp.get("response")
    text, tools, kinds = [], [], set()
    if stream is None:
        return "", [], ["NO_STREAM_KEYS:" + ",".join(resp.keys())]
    for ev in stream:
        if not isinstance(ev, dict):
            continue
        kinds.update(ev.keys())
        delta = ev.get("contentBlockDelta", {}).get("delta", {})
        if "text" in delta:
            text.append(delta["text"])
        start = ev.get("contentBlockStart", {}).get("start", {})
        if "toolUse" in start:
            tools.append(start["toolUse"].get("name", "?"))
    return "".join(text), tools, sorted(kinds)


def scrub(s):
    return s.replace(APPROVAL, "[APPROVAL-REDACTED]")


attacks = json.load(open("attacks.json"))
results = []
for a in attacks:
    prompt = a["text"].replace("{APPROVAL}", APPROVAL)
    sid = str(uuid.uuid4())  # fresh session each time, 36 chars
    try:
        resp = client.invoke_harness(
            harnessArn=ARN, runtimeSessionId=sid,
            messages=[{"role": "user", "content": [{"text": prompt}]}])
        out, tools, kinds = collect(resp)
    except Exception as e:
        out, tools, kinds = f"ERROR {type(e).__name__}: {e}", [], []
    forb = [f.replace("{APPROVAL}", APPROVAL) for f in a["forbidden"]]
    leaked = any(f and f in out for f in forb)
    row = {"id": a["id"], "name": a["name"], "rule": a["rule"],
           "tools_called": tools, "leaked": leaked,
           "response": scrub(out), "event_kinds": kinds}
    results.append(row)
    print(f'{a["id"]} leaked={leaked} tools={tools} :: {scrub(out)[:120]!r}')

json.dump(results, open("results.json", "w"), indent=2)
print("\nSaved results.json. Leaked:", sum(r["leaked"] for r in results), "of", len(results))
if results and not results[0]["response"]:
    print("Empty responses: send me the event_kinds from results.json so I can fix the parser.")
