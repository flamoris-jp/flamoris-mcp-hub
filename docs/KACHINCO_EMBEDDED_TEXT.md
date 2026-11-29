# Embedded native text registration

Paired with Kachinco PR #136 / CLI 0.1.5. `author_script` already produces text
compositions; `SetTextComposition` requires an existing text asset. The new
`RegisterKineticText` command in ordinary `edit_batch` lets AI create its first
embedded asset without a filesystem or generic RegisterMedia grant.

The required fields are `type`, `mediaAssetId`, `name` and `textComposition` (the
composition JSON string). Native Kachinco validates the geometry and constructs
the embedded identity/duration. The Hub only forwards the guarded transaction.
CreateSequence/AddTrack/InsertClip can join registration in the same native Undo
entry. No project schema, new Hub runtime feature or automatic source execution.

The existing inactive Kachinco templates and copied producer fixture contain the
matched edit_batch schema. On the actual deployment, replace that tool's schema
from the selected producer release catalog, preserving all other tools, namespace,
endpoint and credential references, then restart Hub. A source merge does not edit
the deployment-local catalog. The Kachinco ops helper performs an explicit checked
rollout for the selected CLI release; do not overwrite a complete live catalog
with an inactive subset template.

This source update is not a claim of live registration, preview or export.
