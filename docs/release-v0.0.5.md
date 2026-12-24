# ShuJian Cube v0.0.5

This Windows x64 preview makes it easier to follow a job from the first question to the exported answer.

## Watch the work

- Open Task Management to follow two, four, or six jobs at once.
- Scroll each conversation independently. Revisit the first turn or follow live output.
- Inspect model replies, tool activity, review decisions, and saved revisions.
- Compare the working conversation with the examples in the final package.

## Review and repair

The reading editor can consult the source, change a passage, request a revision, or undo an edit.
It checks the revised text before making a final decision.
Unresolved drafts stay pending. A review comment alone does not change the answer.

You can keep B-grade examples for later inspection or exclude them at export.
Discussion messages stay separate from the training conversation.
Saved human feedback can now trigger a targeted repair on the selected turn.
Older jobs keep their original settings.

## More ways to prepare data

- Create open conversations from confirmed facts and a conversation goal.
- Mix document reading with knowledge questions. Use single turns or follow-up questions.
- Reuse parsed sources and inspect document regions for LaTeX transcription.
- Review a saved agent trajectory while keeping its recorded tool history.

## Install or upgrade

Download `ShuJian-Cube-0.0.5-Windows-x64-Setup.exe` from the release assets.
Check the installer against `SHA256SUMS.txt`. Close the existing app before upgrading.
Choose its installation folder to keep local work.
The installer updates the default command list and preserves customized copies.
If you maintain your own list, merge new commands from the repository when needed.

The first installation requires an internet connection. Setup includes a private Python runtime.
Use the browser shortcut if the desktop window needs Microsoft Edge WebView2.
External model services, agent hosts, and optional document models require separate setup.

## Help improve this with us

Preview grades can be wrong. Check a sample before training.
Explanations added to incomplete histories are synthetic and may disagree with the saved answer.
We welcome reproducible examples of missed errors, lost context, and incorrect repairs.
Include the version, the workflow settings, and a small example with sensitive details removed.

See `validation.json` for the checks performed on this build and their limits.
