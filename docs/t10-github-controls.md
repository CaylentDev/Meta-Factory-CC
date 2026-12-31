# T10, part 1: identities, the run workflow and the merge gate

The sign-ins, the run workflow and the merge check [have worked on GitHub](https://github.com/CaylentDev/Meta-Factory-CC/actions/runs/52900119455). The attacks in `prove-controls.yml` need the
setup below to be complete, which only the organization's owner can do.

| Workflow | Starts | Does |
| --- | --- | --- |
| `propose-spec.yml` | By hand | Opens a pull request, as the builder bot, that marks a draft spec approved. The pull request is a draft, so it cannot be merged by mistake before the approving review. Merging it is G0 |
| `factory-run.yml` | An approved spec lands on `main` | Runs G0 to G5, then opens a pull request, or an issue saying why it stopped |
| `merge-check.yml` | Every pull request | Refuses pipeline code unless a factory run accepted that exact commit |
| `prove-controls.yml` | By hand | Attacks the repository as each App, and passes only if GitHub refuses |

**No key is stored anywhere.** GitHub gives each job a signed identity, which is exchanged for a token that lasts minutes to
an hour. An App's trust policy names one workflow file, the `main` branch, one event and one job environment, so a pull
request, another workflow or another job cannot use it.

**Agents and Apps never share a machine.** The build job runs agents and has no GitHub identity. A later job checks every
commit against its author's paths again, because it does not trust what the build job hands over, and only then pushes.

## Setup, once

**Do steps 1 to 3 now if you like. Do step 4 last**, after the remaining hand-built pull requests of Phase 0 are merged:
those are opened under your login, and once the ruleset is on, nobody can approve their own pull request.

### 1. Register the four Apps (H3)

Each link fills in the form. Check it, then choose **Create GitHub App**. Do not generate a private key.

- [Test author](https://github.com/organizations/CaylentDev/settings/apps/new?name=caylentdev-factory-test-author&description=Meta-Factory%3A+test-author&url=https%3A%2F%2Fgithub.com%2FCaylentDev%2FMeta-Factory-CC&public=false&webhook_active=false&contents=write&pull_requests=write)
- [Builder](https://github.com/organizations/CaylentDev/settings/apps/new?name=caylentdev-factory-builder&description=Meta-Factory%3A+builder&url=https%3A%2F%2Fgithub.com%2FCaylentDev%2FMeta-Factory-CC&public=false&webhook_active=false&contents=write&pull_requests=write)
- [Deployer](https://github.com/organizations/CaylentDev/settings/apps/new?name=caylentdev-factory-deployer&description=Meta-Factory%3A+deployer&url=https%3A%2F%2Fgithub.com%2FCaylentDev%2FMeta-Factory-CC&public=false&webhook_active=false&contents=read&deployments=write)
- [Reviewer](https://github.com/organizations/CaylentDev/settings/apps/new?name=caylentdev-factory-reviewer&description=Meta-Factory%3A+reviewer&url=https%3A%2F%2Fgithub.com%2FCaylentDev%2FMeta-Factory-CC&public=false&webhook_active=false&contents=read&pull_requests=read)

Then, for each App, choose **Install App** and select only `Meta-Factory-CC`. If GitHub says a name is taken, pick another
and say so: `policy/data/identities.json` holds the names, and the merge check depends on them.

### 2. Add the trust policies

First create two [environments](https://github.com/CaylentDev/Meta-Factory-CC/settings/environments), `factory-publish` and
`factory-approval`, without required reviewers. Their IDs are the `node_id` values on
[this page](https://api.github.com/repos/CaylentDev/Meta-Factory-CC/environments).

In each App's settings, open **Workload federation** and choose **New policy**. Keep the issuer. Every policy uses the
repository `CaylentDev/Meta-Factory-CC`, the branch `main`, one selected event, and one additional claim, `environment_node_id`.

| App | Workflow file | Event | Environment |
| --- | --- | --- | --- |
| Reviewer | `.github/workflows/factory-run.yml` | `push` | `factory-approval` |
| Reviewer | `.github/workflows/prove-controls.yml` | `workflow_dispatch` | `factory-approval` |
| Test author, Builder, Deployer | `.github/workflows/factory-run.yml` | `push` | `factory-publish` |
| Test author, Builder, Deployer | `.github/workflows/prove-controls.yml` | `workflow_dispatch` | `factory-publish` |
| Builder | `.github/workflows/propose-spec.yml` | `workflow_dispatch` | `factory-publish` |

Choose **Claim**, `environment_node_id`, **Equals**, and paste the ID of the environment in the table. The form does not take the
environment's name, because GitHub accepts either a branch or an environment name, not both. Never create a policy without
this claim: any job in that workflow could then use the App. If an environment is ever deleted and made again, its ID
changes, and sign-ins are refused until the policies are updated.

### 3. Add the client IDs

Under [repository variables](https://github.com/CaylentDev/Meta-Factory-CC/settings/variables/actions), add each App's
client ID from its settings page: `TEST_AUTHOR_CLIENT_ID`, `BUILDER_CLIENT_ID`, `DEPLOYER_CLIENT_ID`, `REVIEWER_CLIENT_ID`.
They are not secrets.

### 3b. Allow the merge check to run

Since 2 December 2026 GitHub
[blocks its trigger, `pull_request_target`](https://docs.github.com/actions/how-tos/administer/control-workflow-execution), in
public repositories, because many projects use it to run a stranger's code. `merge-check.yml` never checks out or runs the
pull request, and its token can only read. In the repository's **Settings**, under **Actions**, choose **Policies** and add an
active policy that targets only `.github/workflows/merge-check.yml` and allows the event `pull_request_target`. Without it the
check never reports, and the ruleset in step 4 blocks every merge.

### 3c. Try the sign-ins

Start [Prove the controls](https://github.com/CaylentDev/Meta-Factory-CC/actions/workflows/prove-controls.yml) from `main`. The
four **Sign in** jobs must pass, and each prints the claims to compare with its App's policy. The next job then fails at the
settings, as it should until step 4 is done, and nothing is attacked.

### 4. Turn on the ruleset (H4), last

Under [Rules](https://github.com/CaylentDev/Meta-Factory-CC/settings/rules), choose **New ruleset**, **Import a ruleset**, and pick
[`.github/rulesets/main.json`](../.github/rulesets/main.json). Set up the
[production approval](t10-production.md#set-up-the-approval-part-of-h4) too. Then, as the owner, run
`GH_TOKEN=$(gh auth token) python3 -m gates.controls confirm` in a clone of `main`: it records that nobody may bypass the ruleset, which
GitHub shows only to administrators. Then start
[Prove the controls](https://github.com/CaylentDev/Meta-Factory-CC/actions/workflows/prove-controls.yml).

### 5. Connect the model (H5), for the live run

In the Claude Console, connect a workload of type GitHub Actions in a workspace with a spending limit. The rule's subject
prefix is `repo:CaylentDev@373037645/Meta-Factory-CC@1509716152:environment:factory-build`, with the claims `ref` =
`refs/heads/main` and `event_name` = `push`. The numbers are the owner's and the repository's IDs, which GitHub
[puts in the subject](https://docs.github.com/en/actions/reference/security/oidc#immutable-subject-claims) of repositories
created after 15 July 2026. Add its IDs as repository variables: `ANTHROPIC_FEDERATION_RULE_ID`, `ANTHROPIC_ORGANIZATION_ID`,
`ANTHROPIC_SERVICE_ACCOUNT_ID` and `ANTHROPIC_WORKSPACE_ID`. **This is the step that can cost money.**

## Checked

- Tests use a GitHub that lives in memory, and a real local git remote for pushing. They cover forged results from the build
  machine (files outside an author's paths, extra or side commits, another lock, another change), approvals of an older
  commit, by the author, by a bot, or later withdrawn, and forged acceptance records.
- 22 defences were removed one at a time. All but one turned a test red. The last, refusing merge commits in a run's history,
  now has a test that does.
- The workflows are checked for stored secrets, unpinned actions, permissions beyond an App's own, and values written into
  scripts.

## Limits

- **GitHub's keyless exchange is in public preview**, so it may change.
- **After step 4, a pull request opened under your login cannot be merged**, because you are the only code owner. Later work on
  the factory itself needs a second login to open it. Until there is one, the owner has to set the ruleset to **Disabled**, merge, set it to
  **Active** again, and run `gates.controls confirm` and `prove-controls.yml`. So the ruleset stops bots and mistakes, not an owner who means to go around it.
- `factory/accepted` is a commit status. A workflow with `statuses: write` could forge one. Bots cannot change workflows, and a
  person's pull request that does so needs a code owner's approval.
- An App can approve a pull request, but the approval does not count, because no App is a code owner. The attack test shows it.
