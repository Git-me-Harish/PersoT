"""Local operator interface for semantic memory proposals and corrections."""

import argparse
import asyncio
import json
import os
import sys
from uuid import UUID

from orbit_gateway.semantic import Proposal, SemanticStore


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "propose", help="Read an ordinary-memory proposal as JSON from stdin"
    )
    commands.add_parser("pending", help="List pending proposal IDs")
    commands.add_parser(
        "export",
        help="Write retained semantic facts and proposal history to stdout as JSON",
    )
    for name in ("review", "confirm", "reject"):
        commands.add_parser(name).add_argument("proposal_id", type=UUID)
    commands.add_parser("forget").add_argument("fact_id", type=UUID)
    args = parser.parse_args()
    store = SemanticStore(os.environ["ORBIT_MEMORY_DB_DSN"])
    if args.command == "propose":
        proposal = Proposal.model_validate_json(sys.stdin.read())
        await store.propose(proposal)
        print(proposal.id)
    elif args.command == "pending":
        print(json.dumps(await store.pending(), default=str, indent=2))
    elif args.command == "export":
        print(json.dumps(await store.export(), default=str, indent=2))
    elif args.command == "review":
        print(json.dumps(await store.review(args.proposal_id), default=str, indent=2))
    elif args.command == "forget":
        await store.forget(args.fact_id)
    else:
        await store.settle(
            args.proposal_id, "confirmed" if args.command == "confirm" else "rejected"
        )


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main())
