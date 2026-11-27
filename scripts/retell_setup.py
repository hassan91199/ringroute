"""Create or update the RingRoute agent on Retell, and bind it to a phone number.

Reads ``retell/conversation_flow.json`` and ``retell/agent_config.json``,
swaps every ``REPLACE_WITH_DEPLOYED_HOST`` placeholder for ``--host`` (the
public URL the app is reachable at, e.g. an ngrok tunnel), sets the demo
business name, then:

1. creates the conversation flow, or updates it if one was created before;
2. creates the agent pointing at that flow, or updates it;
3. with ``--phone-number``, binds that Retell number's inbound calls to the agent.

The IDs Retell returns are saved to ``retell/.retell_state.json`` (gitignored,
environment-specific) so reruns update the same flow/agent instead of creating
duplicates. Rerun it whenever the tunnel URL changes.

Needs ``RETELL_API_KEY`` in the environment or ``.env``.

Usage::

    python -m scripts.retell_setup --host https://abc123.ngrok-free.app \\
        --phone-number +14155550123
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
from pathlib import Path

import httpx
from dotenv import load_dotenv

API_BASE = "https://api.retellai.com"
PLACEHOLDER = "REPLACE_WITH_DEPLOYED_HOST"
REPO_ROOT = Path(__file__).resolve().parent.parent
RETELL_DIR = REPO_ROOT / "retell"
STATE_FILE = RETELL_DIR / ".retell_state.json"

DEFAULT_BUSINESS_NAME = "Summit Plumbing & Heating"
DEFAULT_BUSINESS_TYPE = "plumbing and heating company"


def _replace_host(value, host: str):
    """Recursively replace the host placeholder in every string of a JSON value."""
    if isinstance(value, str):
        return value.replace(PLACEHOLDER, host)
    if isinstance(value, list):
        return [_replace_host(v, host) for v in value]
    if isinstance(value, dict):
        return {k: _replace_host(v, host) for k, v in value.items()}
    return value


def build_flow(flow: dict, host: str, business_name: str, business_type: str) -> dict:
    flow = _replace_host(copy.deepcopy(flow), host)
    flow.setdefault("default_dynamic_variables", {})
    flow["default_dynamic_variables"]["business_name"] = business_name
    flow["default_dynamic_variables"]["business_type"] = business_type
    return flow


def build_agent(agent: dict, host: str, flow_id: str, business_name: str) -> dict:
    agent = _replace_host(copy.deepcopy(agent), host)
    agent["response_engine"] = {"type": "conversation-flow", "conversation_flow_id": flow_id}
    # The voicemail text is on the agent, outside the flow's dynamic variables.
    voicemail = agent.get("voicemail_option", {}).get("action", {})
    if isinstance(voicemail.get("text"), str):
        voicemail["text"] = voicemail["text"].replace("{{business_name}}", business_name)
    return agent


def _check(resp: httpx.Response, what: str) -> dict:
    if resp.status_code >= 400:
        raise SystemExit(f"Retell {what} failed ({resp.status_code}): {resp.text}")
    return resp.json() if resp.content else {}


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {}


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2) + "\n")


def setup(
    client: httpx.Client,
    *,
    host: str,
    business_name: str,
    business_type: str,
    phone_number: str | None,
    state: dict,
) -> dict:
    """Run the create-or-update sequence.

    Updates ``state`` in place as each step succeeds, so a failure part-way
    (e.g. the agent call is rejected) still leaves the flow ID saved and the
    rerun updates that flow instead of creating a second one.
    """
    flow_src = json.loads((RETELL_DIR / "conversation_flow.json").read_text())
    agent_src = json.loads((RETELL_DIR / "agent_config.json").read_text())

    flow_body = build_flow(flow_src, host, business_name, business_type)
    if state.get("conversation_flow_id"):
        flow_id = state["conversation_flow_id"]
        _check(client.patch(f"/update-conversation-flow/{flow_id}", json=flow_body),
               "update-conversation-flow")
        print(f"Updated conversation flow {flow_id}")
    else:
        flow_id = _check(client.post("/create-conversation-flow", json=flow_body),
                         "create-conversation-flow")["conversation_flow_id"]
        print(f"Created conversation flow {flow_id}")
    state["conversation_flow_id"] = flow_id

    agent_body = build_agent(agent_src, host, flow_id, business_name)
    if state.get("agent_id"):
        agent_id = state["agent_id"]
        _check(client.patch(f"/update-agent/{agent_id}", json=agent_body), "update-agent")
        print(f"Updated agent {agent_id}")
    else:
        agent_id = _check(client.post("/create-agent", json=agent_body),
                          "create-agent")["agent_id"]
        print(f"Created agent {agent_id}")
    state["agent_id"] = agent_id
    state["host"] = host

    if phone_number:
        _check(
            client.patch(
                f"/update-phone-number/{phone_number}",
                json={"inbound_agents": [{"agent_id": agent_id, "weight": 1}]},
            ),
            "update-phone-number",
        )
        state["phone_number"] = phone_number
        print(f"Bound inbound calls on {phone_number} to agent {agent_id}")

    return state


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--host", required=True,
                        help="Public base URL of the app, e.g. https://abc123.ngrok-free.app")
    parser.add_argument("--phone-number", help="Retell number to bind, E.164 (e.g. +14155550123)")
    parser.add_argument("--business-name", default=DEFAULT_BUSINESS_NAME)
    parser.add_argument("--business-type", default=DEFAULT_BUSINESS_TYPE)
    parser.add_argument("--fresh", action="store_true",
                        help="Ignore saved IDs and create a new flow and agent")
    args = parser.parse_args(argv)

    host = args.host.rstrip("/")
    if not host.startswith("https://"):
        sys.exit("--host must be an https:// URL that Retell can reach")

    load_dotenv(REPO_ROOT / ".env")
    api_key = os.environ.get("RETELL_API_KEY")
    if not api_key:
        sys.exit("RETELL_API_KEY is not set (put it in .env)")

    state = {} if args.fresh else load_state()
    with httpx.Client(base_url=API_BASE, timeout=30,
                      headers={"Authorization": f"Bearer {api_key}"}) as client:
        try:
            state = setup(client, host=host, business_name=args.business_name,
                          business_type=args.business_type,
                          phone_number=args.phone_number, state=state)
        finally:
            save_state(state)
    print(f"Saved IDs to {STATE_FILE.relative_to(REPO_ROOT)}")


if __name__ == "__main__":
    main()
