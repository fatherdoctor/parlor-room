# Releasing

The steps of a release, in order.

1. **Close the version.** Every issue of the version is merged or moved to the next version. Nothing is merged while
   the review runs.

2. **Before each release: a review of the whole code.** Four readers work at the same time. Each has one question:
   - Is there doubled or dead code?
   - What is the structure, and can the next version be built in parallel?
   - Is it secure?
   - Do the tests cover what they should?

   No reader rates their own part.

3. **Rate each finding.** The level is what a user feels:
   - **High:** messages are lost or wrong, somebody acts for the owner, the room does not run, or the next version
     cannot be built in parallel.
   - **Medium:** a user sees something wrong, or two likely changes would meet in one file.
   - **Low:** a user does not notice.

   Whoever finds it sets the level. The author cannot lower it.

4. **Act on the levels.**
   - **High:** fixed and reviewed again before the release.
   - **Medium:** an issue, first in line for the next version, before new features.
   - **Low:** an issue, taken with other work in that file.

   The release notes name the open mediums.

5. **Check.**
   - Run `scripts/release_check.sh` at the exact commit to be released.
   - Test the page with a browser.
   - Try it once on a phone.
   - The Windows part is done by somebody who has Windows.

6. **Publish.** Merge into `main`, tag, and write the notes. The tag is `v` and the `version` of `pyproject.toml`.

   **A beta** stays on its release branch: no merge into `main`. Its version is `0.3.0-beta.1`, the next one `-beta.2`, and the
   release itself `0.3.0`. Mark it as a pre-release at GitHub, so "Latest" stays the last full release. Say in the notes how to
   go back ([Try a beta, and go back](setup-and-recovery.md#try-a-beta-and-go-back)). A program that looks for the newest tag must
   leave out every tag with a `-`: `sort -V` puts a beta after its release.

7. **Keep a record.** Write `docs/reviews/vVERSION.md` (with the version in place of `VERSION`). It holds the commit,
   the number of findings for each level, and the open mediums.
