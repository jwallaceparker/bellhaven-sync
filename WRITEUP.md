# Bellhaven sync: writeup

**What it does.** A daily pipeline scrapes Bellhaven's 35 communities, pulls the CRM accounts, and turns every difference into a proposal with its evidence. A local review app shows the proposals, and nothing is written until someone approves one. Every decision is stored, so re-runs never re-propose anything already approved or rejected. After my review, all 35 communities match the CRM and a fresh run proposes nothing.

**Matching.** A facility is matched by normalized street address plus state, so "W Main St" and "West Main Street" are the same place. Where the CRM has only a PO Box, it falls back to name similarity within the same city and state. A different address is treated as a different facility: those show up as near misses on the card but are never matched, which is what stopped the Colorado "Amberly Manor" from absorbing Bellhaven's Hudson, OH community. When several accounts share one facility, the survivor is chosen in this order: billing history, already under Bellhaven, Active, most contacts, address written exactly as on the website, then lowest ID so the choice is stable between runs.

**The SOP.** If an account under the wrong parent has both revenue and outstanding AR, it is left untouched and a new account is created under Bellhaven, with `chow_current_account` on the old one pointing to it. Otherwise the account is re-parented. Bellhaven accounts that are no longer on the website are linked to the new operator's account if one exists at the same address (Sandusky to Millstone), and otherwise set to Needs Review rather than retired (Alliance, Coldwater), because "not listed" is not proof of a sale.

**Safety.** Before writing, the app re-reads the account and refuses if the fields changed since the proposal was made. Notes are appended, never overwritten. Rejections can be reopened, and approvals can be undone.

**How I used AI.** I built it with Claude Code. I made the judgment calls (the survivor rule, Coldwater to Needs Review, linking Sandusky to Millstone's existing account, replacing Ashtabula's PO Box with the street address), and I reviewed every proposal before approving it. Claude wrote most of the code and the tests to my spec.

**One note on the CRM.** There are three Inactive "Bellhaven of Marietta" accounts from testing Undo. The API has no delete, so each one carries a note saying it was created in error and undone, and the matcher ignores them.

**What I'd build next.** Run the daily job hosted (the GitHub Actions workflow is in the repo) and post new proposals to Slack. Handle facilities that move address, which are currently treated as a close and an open. Add sign-in and an audit log to the review app so more than one person can use it.
