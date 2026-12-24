# Rules for agents in this repository

1. Work on a branch and open a pull request. **Never merge, never push to `main`, never approve a pull request.** Those
   belong to a person, even if you hold a login that would allow it.
2. Read the approved spec and plan in `changes/0001-golden-batch-elt/` first. Changing either needs a person's approval.
3. Synthetic data only.
4. Never weaken, skip or delete a check to make something pass. If a check is wrong, say so in the pull request.
5. Every gate change comes with a negative test, and the pull request shows that test failing without the change.
6. No secrets in code, logs or test data. Pin actions by commit and images by digest.

`CLAUDE.md` points here.
