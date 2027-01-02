# Design review: comments, comparing versions, approval

**Review**, in a project's header, is for looking at a design together: comment on its faces and parts,
see what changed between two versions, send it to someone as one file, and note which version is approved.
OpenFillet has no server for this. A review travels the way you send files anyway: by e-mail, chat or a
shared folder.

## Comment

Open **Review** and click a face or an edge; the comment is pinned to it. *Whole part* pins it to the
part instead, *Unpin* makes it about the version as a whole. If something is selected in the 3D view
when you open Review, the comment starts there.

Each comment takes replies and can be **resolved** and opened again. A reply that comes after
"resolved", or that crossed with it, opens the comment again, so nothing said is missed. *Ask the
copilot* puts the comment into the message box as a request; nothing is sent until you send it.

A comment belongs to the version it was made on. In another version the pin moves with its face as long
as that face is unchanged, also when FreeCAD gave it another number. When it changed, the pin stays where
the face was, in grey, and the comment says so.

## Compare two versions

Choose an earlier version under **Compare with**, or **Compare** in the version history. *Changes* lists
the parts added, removed, changed and moved, with size, volume, surface area and mass before and after,
and the parameters that differ. The 3D view shows both versions over each other:

| Colour | |
|---|---|
| orange, see-through | only in the earlier version |
| blue | only in the later version |
| purple | where a changed face covers both |
| grey, see-through | the same in both |

*Before* and *After* show one version alone. You can comment on either version while comparing.

## Send it to someone

1. **Send for review…** Choose what the file holds: a title, your name, a message, the version to
   compare with, and the comments so far or not.
2. **Check what it holds.** Before you can save the file, OpenFillet lists what is in it: every name,
   every comment, the part names and the changed parameters.
3. Save the file and send it.

The file is a web page (`Bracket v4 review.html`). It opens in a browser on a computer without OpenFillet
or FreeCAD, and it works without a network: it has no address it could send anything to, and the browser
is told not to let it. In OpenFillet, **Open review…** in the sidebar (or dropping the file on the app)
opens it too, and keeps it under *Reviews received*.

The other person comments, replies or approves, then saves their answer, a small `.ofreview` file, and
sends it back. In the browser page, what they write is only in the window until they save it.

4. Drop the `.ofreview` file on the app, or use **Add a reply file…**. Its comments are added to yours.

Several people can answer the same file, in any order, and you can go on commenting meanwhile. Nothing
is overwritten, and adding a file twice changes nothing. A comment you deleted stays deleted.

### What is in the file, and what is not

It holds triangles of the version (and of the one compared with), part names, sizes, volume and mass, the
list of differences, and the comments and names you left in. It does not hold the FreeCAD model, your
files, the conversation or what you asked the copilot. Anyone with the file can still measure the shape
from its triangles and pass the file on.

Open an `.html` review in a browser only when you trust who sent it, as with any web page sent to you.
Opening it in OpenFillet is safer: OpenFillet reads the data in the file and never runs the page. Names in
a review are what people typed; OpenFillet does not check them.

## Approve

**Approve v4…** notes that a version is approved, by whom, when and with what remark. The version history
shows it, and an approved version is not pruned. An approval can be withdrawn; both stay on record.

**An approval is a note, not a signature.** OpenFillet does not check who somebody is, and anyone who has
the project or a review file could write one. Where you need a proof, sign the file with a tool made for
that.

## When two people change the model

Comments can be merged, models cannot. Agree on one person who changes the model, and have the others
comment. Somebody who did change a copy can [export it](projects.md) and send the `.ofproj`; you import it
as a second project, and take over by hand what you want.

Comments live in the project folder and in an exported project. One file per comment means that Git or a
synchronised folder puts two people's comments together by itself; but only one OpenFillet at a time can
have a project open.

## Limits

- No live editing together, no notifications and no accounts.
- The file holds one version, and one more to compare it with.
- Models are drawn with at most 400,000 triangles in a review; larger ones are shown more coarsely.
- Mass is compared for parts with a material.
- The FreeCAD add-on's panel has no Review; use the app, which opens the same projects.

## For developers

How it works, and why a file and not a service:
[architecture](architecture.md#design-review). The code is `openfillet/web/review*.py`,
`openfillet/scene/snapshot.py` and `openfillet/web/static/review*.js`.
