# The FreeCAD add-on

OpenFillet is mainly a [desktop app](../README.md) with FreeCAD as its engine in the background. The same
copilot also runs as a FreeCAD add-on, for working in FreeCAD's own window: a chat panel docked beside
FreeCAD's 3D view that works on your open document and your selection there. This page covers
installing and using it.

![The OpenFillet chat panel docked in FreeCAD after building the mounting plate](images/freecad-addon.png)

## Install, option 1: Addon Manager (custom repository)

1. In FreeCAD, open **Preferences → Addon Manager**.
2. Under *Custom repositories*, add `https://github.com/Amir-Parsian/openfillet` with branch `main`.
3. Open **Tools → Addon manager**, install **OpenFillet**, and restart FreeCAD.

## Install, option 2: git clone into your Mod folder

Clone the repository into your FreeCAD's Mod folder, for example on Linux with FreeCAD 1.1:

```bash
git clone https://github.com/Amir-Parsian/openfillet ~/.local/share/FreeCAD/v1-1/Mod/openfillet
```

| OS | FreeCAD 1.1 and newer | FreeCAD 1.0 and older |
|---|---|---|
| Linux | `~/.local/share/FreeCAD/v1-1/Mod/` | `~/.local/share/FreeCAD/Mod/` |
| macOS | `~/Library/Application Support/FreeCAD/v1-1/Mod/` | `~/Library/Application Support/FreeCAD/Mod/` |
| Windows | `%APPDATA%\FreeCAD\v1-1\Mod\` | `%APPDATA%\FreeCAD\Mod\` |

From 1.1 on, FreeCAD keeps a folder per version (`v1-1`, `v1-2` and so on). A FreeCAD that was upgraded
from 1.0 keeps using the old folder until your settings are moved to the new one. To see the folder
your FreeCAD uses, run this in its Python console:

```python
import os; print(os.path.join(App.getUserAppDataDir(), "Mod"))
```

The add-on and the [desktop app](install.md) are installed, updated and removed separately; you can have
either one or both.

## Update or remove the add-on

Installed with the Addon Manager: open **Tools → Addon manager**, select **OpenFillet**, click **Update**
or **Uninstall**, and restart FreeCAD. If you no longer want it offered, also remove the repository from
*Custom repositories* in **Preferences → Addon Manager**.

Installed with git: update with `git pull` in the `openfillet` folder inside your Mod folder, and remove
the add-on by deleting that folder. For example on Linux with FreeCAD 1.1:

```bash
git -C ~/.local/share/FreeCAD/v1-1/Mod/openfillet pull      # update
rm -rf ~/.local/share/FreeCAD/v1-1/Mod/openfillet           # remove
```

Removing the add-on keeps what you made with it. To delete that too:

- The folder `openfillet` in FreeCAD's user data folder (the folder that holds `Mod`) has the add-on's
  settings and the MCP server's token.
- Projects are in the folder the desktop app uses too, and API keys are in your system's secure storage:
  see [Delete your settings, projects and keys](install.md#4-delete-your-settings-projects-and-keys).

## Use the panel

1. Open the panel: **Tools → OpenFillet** (in any workbench), or switch to the **OpenFillet** workbench.
2. Open **☰ → Settings… → Models** and set up a model as in [Set up a model](../README.md#set-up-a-model). Choose the
   active profile from the drop-down at the top of the panel.
3. Type a request. The copilot works on the active document; select faces or edges in FreeCAD's 3D
   view to tell it what "these edges" are.

In the panel, **Attach view** sends a screenshot of the 3D view with your message (vision models
only), **Image...** attaches photos, sketches or PDF drawings (you can also paste an image or drop files
on the message box), **Ctrl+Z** undoes one copilot step at a time, **Undo turn** and **Redo turn** take back or bring
back a whole request (up to 50 back), and the **☰** menu exports a transcript to
Markdown, saves and loads conversations as JSON and compacts the conversation. The add-on keeps its
settings in `<FreeCAD user data>/openfillet/config.json`; the desktop app copies them on its first
start and keeps its own from then on.

The panel also has the desktop app's main helpers: projects, the command ribbon, a properties list and
Ctrl+K search, described [below](#the-panels-helpers-projects-ribbon-properties-and-search).

## MCP server in your open FreeCAD window

1. In FreeCAD, choose **OpenFillet → MCP server…** (it's also in the panel's **☰** menu), then click
   **Start**. Tick *Start the MCP server when FreeCAD starts* to keep it on.
2. Copy the setup for your client from the dialog. The dialog fills in your URL and token:
   - **Claude Code** connects directly:
     `claude mcp add --transport http freecad http://127.0.0.1:8766/mcp --header "Authorization: Bearer <token>"`
   - **Other clients that connect to HTTP servers** (Streamable HTTP) need the URL and the
     `Authorization: Bearer <token>` header.
   - **Claude Desktop and other clients that only start stdio servers** use the relay
     `openfillet mcp --connect`. It forwards stdio to FreeCAD and runs in any Python 3.8 or newer,
     without FreeCAD:

     ```json
     {
       "mcpServers": {
         "freecad": {
           "command": "python3",
           "args": ["-m", "openfillet", "mcp", "--connect"],
           "env": {"PYTHONPATH": "/home/me/.local/share/FreeCAD/v1-1/Mod/openfillet"}
         }
       }
     }
     ```

     Without a file name, `--connect` uses the connection file that FreeCAD wrote most recently. The
     dialog's version names the file.

Start FreeCAD and the server before the client connects. If you start them later, reconnect the client
(for example with `/mcp` in Claude Code). `run_python` is offered only if you tick *Offer run_python*
in the dialog.

**Security.** The server listens only on `127.0.0.1`, and every request must carry the token. It also
refuses requests from web pages and requests for other host names. The URL and token are stored in
`<FreeCAD user data>/openfillet/mcp.json` with owner-only permissions. The token stays the same when
FreeCAD restarts, so client setups keep working. To get a new token, delete the file and start the
server again.

The headless MCP server and what clients get are in the [README](../README.md#use-from-an-mcp-client).

## The panel's helpers: projects, ribbon, properties and search

The panel has the same helpers as the desktop app. This section explains how each one works.

### Projects

The add-on uses the desktop app's projects folder: `$OPENFILLET_DATA` if it is set, else
`~/.local/share/openfillet/projects` (`%LOCALAPPDATA%\openfillet\projects` on Windows). Each project is
a folder with `project.json`, `model.FCStd`, `conversation.json` and `files/`.

- **Open a project…** (in the **Projects** menu on the panel's project line, or in **☰**) lists the
  projects, newest first. Opening one opens its `model.FCStd` as a FreeCAD document, makes it active
  and loads its conversation into the panel. If the document is already open, the panel switches to
  it.
- **New project from this document…** asks for a name and saves the active document as the new
  project's `model.FCStd`. The conversation you had about the document goes with it.
- **Save project** saves the model and the conversation now. You rarely need it: the add-on saves both
  after every copilot turn, and the model after every ribbon command. When you close a project document, the add-on
  saves its conversation as well. It doesn't save the model then, because FreeCAD has already asked
  you whether to.
- A project file you open with **File → Open** is recognised as the project and gets its
  conversation.
- **Export project…** (in the **Projects** menu, **☰**, the **Export...** button of the projects list,
  or search) writes the project into one `.ofproj` file: the model, its files, the conversations and the
  version history. If the project has a version history, the add-on asks whether to include it. A
  project open in FreeCAD is saved first, so the file holds it as it is now. **Import a project…** (the
  same places) adds an `.ofproj` file as a new project and offers to open it. The files are the desktop
  app's: see [docs/projects.md](projects.md).

**One conversation per document.** When you switch documents (tab, tree or **Projects**), the panel
switches to that document's conversation. Documents that are not in a project share one
conversation, as before. The copilot is told which project it is working in.
The desktop app can read the saved conversation: it shows the same messages, and you can continue
there.

**Locks.** A project that is open in a program has a `.lock.json` file in its folder (program,
process id, computer, time). The add-on removes its lock when you close the project's document; the
desktop app removes its locks when it stops. A
lock left by a program that crashed on this computer is ignored.

- If the desktop app has the project open, the add-on says so (which program, its process and since
  when) and asks before opening it in FreeCAD. You can still open it, but the two
  programs would overwrite each other's saves.
- If a project document opened with **File → Open** is locked by the desktop app, the panel opens it
  but warns you in the chat and doesn't save it as a project.
- While the add-on has a project open, the desktop app's requests that need its model are refused
  (HTTP 423) with a message that the project is open in FreeCAD and should be closed there first.

### Ribbon

The ribbon under the project line shows the commands for what you have selected in FreeCAD's 3D
view or tree. It shows the same commands as the desktop app's ribbon, without the view buttons:

| Selection | Commands |
|---|---|
| Edges of one part | Fillet, Chamfer |
| Faces of one part | Hole (one flat face: at the point you clicked, or its centre), Shell (the faces become openings) |
| A sketch | Extrude, Pocket (Pocket for sketches in a Body) |
| Anything | Material, Colour, Appearance (a look for rendered pictures; FreeCAD's own 3D view shows only its colour), Mass (solids), Delete, Measure (one or two things), Ask copilot |
| A part of an assembly, or nothing when the document has one assembly | Explode, Board, Assemble ([the assembly's parts apart, on a board, or assembled again](assemblies.md#exploded-views-and-parts-on-a-board)) |

**Ask copilot** offers requests about the selection, such as "Fillet these edges with the largest
radius that still works.", and writes the one you pick into the message box.

Commands that need values open a small dialog. It checks the values before running and remembers
them for next time. A command that can't apply to the selection is greyed out, and its tooltip says
why. Each command runs the same tool as the desktop app's button, with the same checks, as one
undo step named "Copilot: <tool>" in FreeCAD's **Edit → Undo**. At its next turn the copilot is told which ribbon commands you ran, so it knows what changed.

The command definitions and checks are in `openfillet/scene/ribbon.py`. The desktop app's
`POST …/command` runs through the same `prepare_command` and `execute_command`.
`web/static/ribbon.js` still builds the page's ribbon. `tests/test_ribbon.py` checks that its commands,
fields, defaults and messages match the Python module.

### Properties

**Properties** under the ribbon is a collapsed, read-only list of the selection's properties, built
by `scene/properties.py` like the desktop app's panel: the object's type, placement, dimensions,
and so on, or the measurements of a selected face or edge. Values set by an expression are
shown in italic. Click the header to open or close it. The add-on remembers whether it was open, and
computes nothing while it is closed.

### Search

**Ctrl+K** anywhere in FreeCAD (or the magnifier button, or **Tools → Copilot search (Ctrl+K)…**)
opens a search box. It searches:

- the ribbon commands for the current selection,
- things to ask the copilot (the desktop app's feature catalogue, `web/features.py`),
- the desktop app's projects,
- the objects in the active document (picking one selects it).

Matching forgives typos ("filet" finds Fillet) and word order. It uses the desktop app's matcher, which
`openfillet/web/search.py` ports from `web/static/search.js`. `tests/test_search.py` runs both on the
same queries (with Node.js, when it is installed) and checks that they rank the same.
Items you chose recently come first. If nothing matches, Enter writes your text into the message box.

Ctrl+K is an application shortcut set by the panel. It isn't listed in FreeCAD's
**Tools → Customize → Keyboard**, and it doesn't work while another dialog is open.

### Settings kept in FreeCAD

The ribbon's remembered values, the Properties open state and recent search items are stored in
FreeCAD's parameters under `BaseApp/Preferences/Mod/OpenFillet` (`RibbonValues`, `PropertiesOpen`,
`SearchRecent`).
