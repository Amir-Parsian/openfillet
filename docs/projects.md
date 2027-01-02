# Projects: where they are saved, export and import

## Saving

A project is saved as you work. There is no Save button: after every request to the copilot, every
toolbar command, every added file, undo and restore, the app writes the model, the conversation and the
version history to the project's folder. When you start the app again, it continues where you stopped.

The projects are folders in the app's data folder: `~/.local/share/openfillet/projects` on Linux and
macOS (`$XDG_DATA_HOME/openfillet/projects` when that is set), `%LOCALAPPDATA%\openfillet\projects` on
Windows. Set `OPENFILLET_DATA` to keep them somewhere else. `openfillet project list` lists them. The FreeCAD add-on
opens the same projects.

```
<project id>/
    project.json        name, description, model profile, file list
    model.FCStd         the model
    conversation.json   the open conversation; conversations/ holds the archived ones
    images/, attachments/, branches/
    files/              uploaded files and everything the copilot exported
    history/            the versions of the model (docs/history.md)
    review/             comments and approvals (docs/review.md)
    usage.json          tokens and cost
```

## Export a project

**⋯ → Export project…** in a project's header writes the whole project into one `.ofproj` file: the
model, its files, every conversation, the version history and the usage record. Keep it as a backup,
move it to another computer, or send it to someone who uses OpenFillet. To have someone look at a
version and comment on it, send a [review](review.md) instead: it holds much less.

The version history can be most of the file. To leave it out, search (Ctrl K) for *Export the project
without its version history*. The file then holds the current model, the files and the conversations.

A project cannot be exported while the copilot is working on it. Wait for it to finish or press Stop.

From the command line (no FreeCAD needed):

```bash
openfillet project export "Pump housing"                  # writes "Pump housing.ofproj" here
openfillet project export 3f2a ~/backups/ --no-history   # by the start of its id, into a folder
```

The project is found by its name (case ignored), its id or the start of its id.

In the FreeCAD add-on: **Projects → Export project…** on the panel's project line, the **Export...**
button in the projects list, or search. The add-on asks whether to include the version history when the
project has one. If the project is open in FreeCAD, it is saved first.

## Import a project

**Import project…** in the sidebar, or drop an `.ofproj` file anywhere on the app, adds the project as a
new project and opens it. The project gets a new id, so a backup can be imported beside the project it
came from. If a project with the same name exists, the new one gets " (2)" after its name.

In the FreeCAD add-on: **Projects → Import a project…**, the **Import...** button in the projects
list, or search. The add-on offers to open the new project.

```bash
openfillet project import "Pump housing.ofproj"
openfillet project import backup.ofproj --name "Pump housing, March"
```

The app tells you:

- when the archive has no version history. The imported model is then the project's first version.
- when the model profile the project used is not set up on this computer. The project then uses your
  default model. API keys are never in an archive.
- when entries of the archive were skipped because they are not part of a project.

In the app, the upload limit applies (512 MB, `openfillet serve --max-upload-mb`). Import a larger
file with `openfillet project import`, or export it again without its version history.

## What an archive holds

An `.ofproj` file is a zip archive. Rename it to `.zip` to look inside it. It holds
`openfillet-project.json` (format version, the OpenFillet version that wrote it, the project's name,
whether the history is included) and the project folder's files listed above. It leaves out the lock
of the program that has the project open, FreeCAD's backups of the model (`*.FCBak`), damaged models
that were set aside, temporary files and hidden files.

**Check what you share.** The conversation holds your requests, the copilot's replies, screenshots and
attached images and PDFs, the review holds the names and comments of everyone who wrote in it, and the
files may hold more than the model you mean to send.

Importing reads only those names. It skips paths that try to leave the project folder, refuses a
model that is not a sound FreeCAD file, and limits the unpacked size (8 GB) and the number of entries
(50,000). Nothing is half imported: the project appears only once all of it is in place. An archive
from a newer OpenFillet whose format this version does not know is refused with a request to update.

## For developers

- `openfillet/web/archive.py`: `export_project(store, pid, path, include_history)` and
  `import_project(store, path, name)`, without FreeCAD.
- `GET /api/projects/<id>/archive[?history=0]` downloads the archive (409 while a turn runs);
  `POST /api/projects/import[?name=]` takes the file as the request body and answers
  `{project, notes}` (201).
