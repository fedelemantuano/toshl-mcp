# Issue tracker

Use Local Markdown in this repository for feature specifications and tickets.

## Feature layout

- Save the feature specification at `docs/features/<feature>/spec.md`.
- Save each implementation ticket at
  `docs/features/<feature>/issues/<NN>-<slug>.md`, numbered from `01` in
  dependency order. Use lowercase, hyphenated feature and ticket names.
- Give each ticket a `Status:` line using the [triage values](triage-labels.md),
  a `Blocked by:` line with relative links to its prerequisite tickets or
  `None`, and a checklist of acceptance criteria. Record model and thinking
  recommendations when requested.

When `to-spec` or `to-tickets` says to publish, write the corresponding Markdown
files at these paths. To fetch a ticket, read its path directly or resolve its
number inside the feature's `issues/` directory. Append ticket discussion under
`## Comments` and update triage state on its `Status:` line.

## Wayfinding

- Save a wayfinding map at `docs/features/<feature>/map.md` and its child tickets
  under the same feature's `issues/` directory.
- Record each child's `Type:` and `Status:`. Follow its `Blocked by:` links to
  check that all prerequisite tickets are resolved before claiming it.
- Claim a child by setting `Status: claimed`. Resolve it by appending an
  `## Answer`, setting `Status: resolved`, and linking the answer from the map's
  Decisions-so-far section.
