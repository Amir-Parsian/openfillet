# Version history and conversations

In the web and desktop app, every change to the model is a *version*. A version can come from a
copilot request, a ribbon or property command, an imported file or a restore. **↶ Undo** and
**↷ Redo** step through the versions. The **History** panel lists them all, and from it you can
restore or download any one. Conversations are archived, not deleted.

## Using it

- **Undo / Redo.** The ↶ and ↷ buttons next to the message box do this, and so do the keyboard
  shortcuts Ctrl+Z (⌘Z) for undo and Ctrl+Shift+Z or Ctrl+Y for redo. The shortcuts only work while
  the cursor is not in a text field. Undo takes back the last change, whether it was a whole copilot
  request or a single command such as a fillet or a colour. Press it again to go back further.
- **History** (the button next to them, or ⋯ → *Version history…*). Each version shows a thumbnail,
  when it was made and what made it: the request text, or the command and its values. *Restore*
  makes an earlier version the model again. The restore is itself a new version, so Undo takes it
  back. *Download* saves that version as a FreeCAD file. A version that was undone stays in the
  list, marked *Undone*, until a newer change replaces it; you can still restore it. *Compare* shows
  what changed between that version and the current one ([review](review.md#compare-two-versions)).
- **The copilot is told.** When you undo, redo or restore, a short note goes into your next message.
  The copilot therefore knows the model changed and doesn't build on parts that are gone. (A
  command you undo before the copilot ever heard of it is simply dropped from the next message.)
- **Conversations** (⋯ → *Conversations…*). *New conversation* archives the open conversation.
  The list lets you reopen, rename or delete conversations; deleting one asks you first. Reopening
  a conversation brings back its chat and its compaction checkpoint, but **not the model**. The
  model stays as it is now. To go back to the model from that time, use History.

Existing projects need nothing: their current model becomes the first version (*"The model when its
history began"*) the first time they are opened, and their conversation becomes the open one.

## Limits

The history keeps up to `history_max_versions` versions (default 100) and up to `history_max_mb`
megabytes of model files (default 1024). When it grows past either limit, the oldest versions are
pruned. The current version and the versions somebody [approved](review.md#approve) are never pruned.
Both settings live in `config.json`. Identical models are stored once, so undoing and redoing costs no
space.

## How it works

Each project has a `history/` folder:

```
history/versions.json   the versions, the current one, the redo stack, turn marks, pending notes,
                        other fingerprints of the same models
history/<hash>.FCStd    the model of one or more versions
history/<hash>.png      its thumbnail (192×144, skipped if it takes longer than 1.5 s to render)
```

Each change saves `model.FCStd` and records it as a version, but only if the model changed. The
*fingerprint* that decides this hashes the FCStd archive with everything removed that FreeCAD
rewrites without a real change:

- the save time
- the document's label
- the objects' "touched" flags
- the shapes' BREP files, which gain a triangulation once a shape is shown; a geometric signature of
  each shape replaces them (its type, the counts of solids, faces and edges, volume, area, bounding
  box and vertices; the box is measured on a copy without the triangulation, because FreeCAD
  otherwise measures the triangles, which are smaller than a curved face)

FreeCAD also doesn't write a model back as it read it. A rotation comes back from its axis and
angle, which can change its last digit; a sketch gets another attacher engine; an element map gets
other numbers; dependencies are listed in another order. Which of these happen depends on the
FreeCAD version. In FreeCAD 1.0 and 26, a model with an assembly or a body always has one (in the
XZ plane of its origin), and so do many parts turned to an odd angle. A version that was loaded
from its file therefore gets another fingerprint at its next save than the document that made it
had.

The history doesn't try to list these differences. Whenever a version is loaded (by undo, redo or
a restore, or when a project is opened again and its file still is the current version), the app
lets FreeCAD save a copy of the document and notes that copy's fingerprint in `versions.json`
(`same`) as one more of the same model. A later save is then no change. The copy is deleted and
the model file isn't written. If an object of the version is missing from the copy, this FreeCAD
couldn't load the whole model (an assembly in a FreeCAD without the Assembly workbench, say), and
nothing is noted: the next save is a change. Without this, the first save after an undo became a
version named *Changes not yet in the history*, which emptied the redo stack.

A model file that has none of the current version's fingerprints when its project is opened was
changed elsewhere, for example in FreeCAD itself. It becomes a version of its own at the next change
or undo.

Versions form a tree. Each version's `parent` is the version it was made from.

- *Undo* moves to the parent and pushes the current version onto the redo stack.
- *Redo* pops it again.
- A new change or a restore clears the redo stack.

Before undo, redo or restore, any change that is not yet recorded is saved as a version first, so
nothing is lost. These actions close the FreeCAD document, copy the version's file over the model,
open it again and start a fresh tool context. They return 409 while the copilot is working.

Conversations work like this:

- The open conversation stays in `conversation.json`.
- `conversations.json` lists the open conversation and the archived ones.
- Archived conversations live in `conversations/<id>.json`.
- An empty conversation is dropped rather than archived.

### HTTP routes

```
POST   /api/projects/<id>/undo | redo            -> {undone|redone: 0|1, version, history}
GET    /api/projects/<id>/history                versions, newest first
POST   /api/projects/<id>/history/<v>/restore    -> {restored, version, history}
GET    /api/projects/<id>/history/<v>/model      the version as a FreeCAD file
GET    /api/projects/<id>/history/<v>/thumbnail  PNG
GET    /api/projects/<id>/conversations          open conversation first, then archived ones
POST   /api/projects/<id>/conversations/<c>/open continue conversation c
PATCH  /api/projects/<id>/conversations/<c>      {title}
DELETE /api/projects/<id>/conversations/<c>
POST   /api/projects/<id>/reset                  archive the open conversation, start a new one
```

### Restoring the model to before a request

Every copilot turn records a *turn mark*: the conversation it belongs to, the request number, and
the version that was current when the request started. `ProjectService` has two methods for this:

- `version_before_turn(pid, turn, conversation=None)` returns that version, or `None` if the
  request is from before the history began or its version was pruned.
- `restore_before_turn(pid, turn, conversation=None)` makes that version the model again, as a new
  version labelled *"Restored the model from before request N"*.

`turn` counts from 0 over the user's requests as the transcript shows them, and `conversation`
defaults to the open one. `restore_before_turn` returns 404 if the version is unknown. These methods
are meant for features such as editing and re-running an earlier request.

## FreeCAD add-on

The add-on's panel doesn't have the version history. Instead, its **Undo turn** goes back one
request at a time, up to 50 requests. **Redo turn** (next to it, and *Redo AI turn* in the ☰ menu) brings an
undone request back. Both use FreeCAD's own undo stack, so they stop where you changed the model
yourself. The command-line copilot has `/undo` and `/redo` in the same way.
