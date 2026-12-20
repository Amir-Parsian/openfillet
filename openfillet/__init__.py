"""OpenFillet - an AI CAD assistant with FreeCAD as its engine.

It runs as a desktop app of its own (FreeCAD in the background, without its
GUI), as an add-on inside FreeCAD, as a web server, from the command line and
as an MCP server. The package is split into layers that only depend downwards:

* ``openfillet.llm``    - provider-neutral chat/tool-use layer (Anthropic,
  OpenAI-compatible servers, Google Gemini) built on the Python standard
  library only, so it runs inside FreeCAD's bundled interpreter.
* ``openfillet.tools``  - the CAD tool registry and the FreeCAD tool set.
* ``openfillet.agent``  - the agent loop, prompts and document context.
* ``openfillet.gui``    - the Qt chat panel that lives inside FreeCAD.
* ``openfillet.web``    - the app's interface and its server: projects, CAD
  uploads and downloads, the 3D view, settings.
* ``openfillet.desktop`` - the desktop app: finds FreeCAD, runs it as the
  engine in the background and shows the interface in a window.
* ``openfillet.mcp``    - the MCP server, so MCP clients can use the CAD tools.
* ``openfillet.cli``    - a headless runner (FreeCADCmd / plain Python).

Nothing in this module imports FreeCAD, so the package can be imported (and
unit-tested) outside FreeCAD.
"""

import os

__version__ = "0.2.0"

PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
RESOURCES_DIR = os.path.join(PACKAGE_DIR, "resources")
ICON_PATH = os.path.join(RESOURCES_DIR, "icons", "copilot.svg")
