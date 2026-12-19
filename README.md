A smart application that connects distribution houses, volunteers and shelters. AI allocates goods fairly, deciding which goods go to which shelter and in what quantity. Registered volunteers get alerts matched to their location and preferences, so they can deliver goods from distribution houses to shelters.

## Docs

- [Requirements](docs/internal/REQUIREMENTS.md), [implementation plan](docs/internal/IMPLEMENTATION-PLAN.md), [HLD](docs/internal/HLD.md), [design doc](docs/designs/warm-link.md)
- [Contracts](docs/internal/CONTRACTS.md): where the shared shapes live and the rules every part builds against

## Repo layout

| Path | What |
|---|---|
| `backend/src/warmlink/shared/` | Contracts: enums, table rows, API bodies, config defaults, IDs, order state machine |
| `backend/tests/` | pytest; `fixtures/assignment/` is the shared seed and expected 5 AM run |
| `infra/` | AWS CDK app (Python): DynamoDB tables and SSM defaults so far |
| `app/` | Web app (React + TypeScript + Vite), wrapped with Capacitor for Android |

New code goes in `backend/src/warmlink/<area>/` (for example `allocation`, `matching`, `api`), one subpackage per area.

## Getting started

Needs [uv](https://docs.astral.sh/uv/) and Node 24.

```sh
uv sync                      # Python 3.13, backend + infra dependencies
uv run pytest                # tests
cd infra && npx aws-cdk@2 synth   # build the CloudFormation template (deploy needs AWS credentials)
cd app && npm install && npm run dev
```

Branch per piece of work, merge into `main` with `git merge --no-ff`.
