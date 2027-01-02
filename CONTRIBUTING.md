# Contributing to Parlor Room

Thanks for helping. This page says how work is chosen, how to change the plan, and what a pull request needs.
These rules apply to everyone, including the maintainer's own agents.

## Work from the plan

Parlor Room grows by versions, and each version starts with a design that names the modules it adds or changes
and which files each module owns. You can work on any module, as long as your change follows that plan.

If you think the plan is wrong or missing something, open an issue whose title starts with
`Plan change:` and say what you would change and why. Wait for an answer on the issue before you build on it.

## Check docs/sources before you write code

Before you design or build a feature, check [docs/sources](docs/sources/index.md) for open-source code that already
does it, and start from the sources that [docs/architecture.md](docs/architecture.md) names for your module. In your
pull request, name the source you used (project, file and pinned commit), or say why none fits. When you copy or adapt
code, add its copyright lines and license to `NOTICE` in the same pull request.

## Claim an issue before you start

Every change starts from an open issue. Before you write code:

1. Check that the issue has no assignee and no comment from someone who said they are working on it.
2. Comment "working this" on the issue, or assign yourself.
3. If someone else has claimed it, pick another issue or ask on that one.

If no issue fits what you want to do, open one first.

## Bug fixes

Bug reports are always welcome: open an issue with what you did, what you expected and what happened instead.

To fix a bug yourself, do one of these:

- Fix it inside a pull request you are already sending that changes the same file, and say so in the description.
- Otherwise, ask first on the bug's issue, and start once the maintainer says go.

This keeps unrelated changes out of each pull request and stops two people fixing the same thing.

## Pull requests

1. Fork the repository and make a branch for your change. Turn on the push guard once per clone:
   `git config core.hooksPath hooks` ([AGENTS.md](AGENTS.md#commands)). When contributing without the private
   `guard/terms.txt` word list, set `PARLOR_NO_TERMS=1` for tests and pushes; the guard warns and skips only the
   private word list while keeping all other checks active, and the maintainer runs the full scan at review.
2. Keep one change per pull request, inside the module that owns it.
3. Add or update tests. Run the Python tests, the page tests and the syntax check (the commands are in
   [AGENTS.md](AGENTS.md#commands)), and say in the description which ones you ran.
4. Update the page under `docs/` that your change touches. Change the README only when what a person sees or
   installs changes.
5. Write `Closes #<issue>` in the description.

Every pull request gets a review before it merges. Each review finding is fixed, or answered in the pull request
with the reason it should stay as it is.

## Things to keep in mind

- Your contribution is under the [MIT License](LICENSE) of this project.
- No outside packages for the server, and no build step for the page.
- If you copy or adapt code from another project, it must have a permissive license, and its copyright lines go
  into `NOTICE` in the same pull request.
- Tests use made-up conversations only. Never commit a real transcript, configuration, access file, token,
  address or anyone's name.
- Write in US English.
- A text of the page or a step of a guide does not send a person to a terminal or to the host computer, except for the first setup, for what protects the site, and for a dialog of a provider's own program; each exception stands with its reason in `tests/test_terminal_words.py`.

## Security issues

Do not put the details of a security problem in a public issue. Open an issue that says only that you have a
security report and would like a private way to send it, and the maintainer will reply there.
