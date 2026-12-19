# FreeCAD Addon Index: requirements and how OpenFillet meets them

This page collects what the FreeCAD Addon Index requires of an AI add-on, what OpenFillet does for each
rule, and what is left before it can be submitted. The rules are quoted from the FreeCAD Addon Academy
as read on 11 December 2026:

- [Qualities](https://freecad.github.io/Addon-Academy/Topics/Addon-Index/Index/Qualities)
  (`FreeCAD/Addon-Academy`, `Source/Topics/Addon-Index/Index/Qualities.md`, commit `cf37113`, 2 Dec 2026)
- [Publishing to the Index](https://freecad.github.io/Addon-Academy/Guides/Publishing/Indexed)
  (`Source/Guides/Publishing/Indexed.md`, same commit)
- the Index itself, [`FreeCAD/Addons`](https://github.com/FreeCAD/Addons) (`Data/Index.json` and the
  `Addon-Addition` issue template, commit `a61d59c`, 11 Dec 2026). The older
  [`FreeCAD/FreeCAD-addons`](https://github.com/FreeCAD/FreeCAD-addons) repository is now the *Legacy
  Index* for FreeCAD before 1.0; its README sends new submissions to the new Index.

Rules change; check the pages above again before submitting.

## Ask before sending anything

> **Ask before sending anything.** Before any request reaches a remote AI service, even one that only
> lists models, the addon asks for consent inside FreeCAD; a notice in the README is not enough. The
> request names the service and every kind of data sent, including anything sent automatically (for
> example prompts, object names and dimensions, file paths, file contents, screenshots, and error
> output). Consent is per service and is asked again when the service or the kinds of data change.

and, under *Compliance*:

> The addon complies with GDPR, doesn't send user data to 3rd parties unless expressly permitted by the
> user, and in permitted cases keeps the data to the minimum required.
>
> The addon is open, clear and direct with the user about any external connections, services, etc. it
> uses, what data it sends, when and how often it does so, etc.
>
> The addon informs its users and re-requests consent if its use of their data changes.

What OpenFillet does (`openfillet/llm/consent.py`):

- **What is remote.** A *service* is the origin (`scheme://host:port`) of a profile's base URL, or of the
  protocol's default URL when the field is empty. Endpoints on this computer (`localhost`,
  `*.localhost`, `127.0.0.0/8`, `::1`) need no consent; every other host does, also one on the local
  network.
- **Where it is enforced.** Every provider adapter sends its requests through `Provider.http`, and
  whatever transport is assigned there is wrapped in a gate that checks consent for the request's URL
  before anything is sent (`ConsentGate` in `llm/base.py`). So no code path can reach a remote service
  without consent: chat turns, conversation summaries (compaction), *Fetch models*, *Test connection*
  and benchmark runs all go through it. Without consent the request fails with `ConsentRequired`
  ("Nothing was sent"). OpenFillet's MCP server makes no model requests at all (the MCP client's model
  does the work), and it has no sampling.
- **Where it is asked.** Before the first request to a service:
  - in the FreeCAD add-on, a Qt dialog (`gui/consent_dialog.py`) when you send a message, compact the
    conversation, or press *Fetch* or *Test connection* in Settings;
  - in the desktop app and the web server, the server refuses such requests with HTTP 428 and a
    description of the service (`web/consent_api.py`); the page asks in a dialog (`static/consent.js`),
    records the answer (`POST /api/consent`) and repeats the request. The check is on the server, so a
    page that skips the dialog still sends nothing.
  - on the command line, see [Headless use](#headless-use).
- **What the question says.** The service's name and host, and every kind of data it receives
  (`DATA_KINDS`): the conversation and tool calls; the system prompt with custom instructions; the
  document summary and selection (object names, labels, types, sizes, positions, dimensions,
  parameters, materials, picked faces and edges); tool results (measurements, geometry data, object
  properties, file names and paths, error messages and FreeCAD output, output of approved Python
  code); contents of text files the tools read; screenshots of the 3D view; summaries of older turns;
  the API key and model name (and what *Fetch models* and *Test connection* send). It also says what is
  not sent (CAD files are not uploaded as files; nothing goes to the makers of OpenFillet) and that the
  permission can be withdrawn.
- **Per service, asked again on change.** Consent is stored per service origin with a fingerprint of
  `DATA_KINDS`. Another host, or a changed base URL pointing to another host, is asked about again; so
  is every service when a new version changes what is sent. A summary model on a service you have not
  allowed is not used; summaries then go to the model in use.
- **Revocable.** Settings lists the allowed services: *Behaviour → Model services you allowed* in the
  app, *Privacy* in the add-on, `openfillet consent` on the command line. Withdrawing one makes CAD
  Copilot ask again before the next request.
- **Where it is kept.** `consent.json` next to the settings file, written with owner-only permissions:
  the add-on, the desktop app and a CLI `--config` file each have their own.

## No default service, no keys found on the system

> **No default service.** No remote AI service is selected by default, and the addon doesn't use API
> keys or logins it finds on the system, such as environment variables or another program's saved
> login, until the user has consented to that service.

- The default settings still list Anthropic, OpenAI, Gemini and Ollama, but the one selected by default
  is **Ollama (local)**. A remote service is used only when you pick it, and then only after you allow
  it.
- A profile's key environment variable (`ANTHROPIC_API_KEY` and so on) is read only once its service
  is allowed: `Profile.has_key` and `ProviderConfig.resolved_api_key` are the only places that read
  such variables, and both check consent first (`tests/test_consent.py` checks that no other code reads
  them). Until then Settings says the key in that variable will be read after you allow the service.
  OpenFillet reads no other program's saved logins.

## Credentials in secure storage

> **Credentials go in secure storage**, where the system provides it (see Compliance).
>
> The addon makes an effort to use secure storage options of the user's system if it saves data
> locally.

What OpenFillet does (`openfillet/keystore.py`, standard library only):

| System | Store | How |
|---|---|---|
| macOS | login Keychain | `/usr/bin/security`; the key goes in through `security -i` on standard input, never on the command line |
| Windows | Credential Manager | `CredWriteW`, `CredReadW`, `CredDeleteW` through `ctypes`; generic credentials named `openfillet:<account>` |
| Linux and other Unix | Secret Service (GNOME Keyring, KWallet, KeePassXC) | libsecret's `secret-tool`, key on standard input; used when it is installed and a keyring answers |

- The settings file keeps `"api_key": ""` and a reference (`"key_store"`: backend and a revision per
  profile). Each key is stored under the service `openfillet` and an account made of the profile id
  and a hash of the settings file's path, so the add-on and the desktop app keep separate keys.
- **Migration.** Keys that an earlier version wrote into `config.json` are moved into the store the
  first time the settings are loaded, and removed from the file.
- **Fallback.** Without a secure store (or when it refuses a key), keys stay in the settings file,
  written with owner-only permissions as before, and Settings says so (under the key field in the app,
  on the *Privacy* tab in the add-on). `OPENFILLET_KEYRING=off` chooses the file on purpose, for
  example on a headless server.
- Keys are never sent to the page: it only learns whether a key is saved and where keys are kept.
- Tests: `tests/test_keystore.py` covers the settings round trip, migration, fallback and errors with
  a fake store, the macOS commands against a stub of `security`, the Windows structures against a fake
  `advapi32`, and the Linux backend both against a stub and against a real gnome-keyring in a private
  D-Bus session (when `secret-tool`, `dbus-run-session` and `gnome-keyring-daemon` are installed).
  The macOS and Windows backends have not been run on real macOS or Windows yet.

## Headless use

The CLI, the benchmark and scripts have no dialog. They consent in one of these ways:

- `--allow-remote` on `chat`, `models` and `bench`: for this run only, for the services of the profiles
  the run uses; the CLI prints what is sent to standard error. Benchmark worker processes inherit it
  (`OPENFILLET_ALLOW_REMOTE`, which only the CLI and the benchmark workers read).
- `openfillet consent --grant PROFILE` once: shows the question and asks y/N (`--yes` skips the
  question). This is the same permission the app and the add-on record, kept in `consent.json` next to
  the settings file. `openfillet consent` lists the services; `--revoke PROFILE` withdraws one.
- On an interactive terminal, `chat` and `models` ask y/N themselves.

Without any of these, the command stops before sending anything and says how to allow the service.
Benchmark replays (`bench --replay`) send nothing and need no consent.

## Other rules for AI add-ons: status

These are outside this change; they are listed so that nothing is missed before submitting.

| Rule (shortened) | Status |
|---|---|
| *Show the code, then wait for approval* ... "Tools that read or write files at paths the model chooses also need approval" | `run_python` asks first in the add-on, the app and the CLI. The file tools (import/export, drawings, bill of materials) do not ask in the add-on; in the app they are confined to the project folder. **Needs a decision before submitting.** |
| *Automatic approval is opt-in*: off by default, "warns in the interface itself ... that the model's code will run with the user's full permissions" | Off by default. Check that the Settings checkbox itself carries the warning (not only a tooltip). |
| *Bridges keep the agent's approval prompt*; "When started, the bridge warns inside FreeCAD that connected agents can run code with the user's full permissions." | `run_python` is off by default for MCP (`--allow-python`). Check the warning in *OpenFillet > MCP server*. |
| *Listeners always require authentication*; loopback by default | The MCP listener in FreeCAD and the app's engine bind to `127.0.0.1` and require a token. |
| *Agent files stay private* | Tokens, the connection file, `consent.json` and the settings file are owner-only. |
| *No implied endorsement* | Name, icon and description are OpenFillet's own. |

## Repository age and "not alpha"

> The addon's repository and overall codebase must be at least 30 days old.

The repository's first commit is from **30 November 2026**, so it reaches 30 days on **30 December
2026**. Submit on or after that date. Nothing to code.

> The addon is substantially complete: "pre-alpha" and "alpha"-level code is not suitable for inclusion
> in the Index. The addon's main documentation page should be clear which features a user should expect
> to work and which should not.

and from *Publishing to the Index*:

> Addons in the index are expected to be substantially complete and functional. ... The Index is not
> suitable for "alpha"-level testing.
>
> An addon with no evidence of user testing, or that is clearly too new to have received meaningful
> community feedback, is not yet suitable for inclusion in the Index.

The Index does not define "alpha" by a version number; it is about the add-on's state and how it is
presented. Checked on 11 December 2026: `package.xml`, `pyproject.toml`, `openfillet/__init__.py` and
the README contain no `alpha`, `beta`, `pre-release`, `experimental` or `WIP` marker, and no
pre-release suffix (`<version>0.1.0</version>`; the manifest accepts SemVer such as `1.0.2-beta`, which
would signal a pre-release). Nothing needed changing in the metadata.

**Recommended (not done here; the version is bumped with the release):** release the version that is
submitted as **1.0.0** (`<version>` and `<date>` in `package.xml`, `version` in `pyproject.toml`,
`__version__` in `openfillet/__init__.py`), and tag it. Under SemVer a `0.x` version means "initial
development, anything may change", which a reviewer can read as alpha. Also:

- add a short *What works / known limitations* section to the README, as the Qualities ask (done:
  [What works and what doesn't yet](../README.md#what-works-and-what-doesnt-yet));
- collect evidence of user testing before submitting (for example a forum thread or issues from
  testers), as *Publishing to the Index* recommends;
- tag the GitHub repository with the `freecad` and `addon` topics;
- consider a release branch for the Index to track (best practice: the manifest's `<url ... branch>`
  must then name that branch, and `<version>`/`<date>` go up each time it changes).

## Draft submission

Submission is an issue in [`FreeCAD/Addons`](https://github.com/FreeCAD/Addons/issues/new/choose) of
the type **Addon - Addition** (or the Codeberg mirror, or a post in the Addons subforum). The form has
two fields:

**Repository:** `https://github.com/Amir-Parsian/openfillet`

**Notes:**

```text
OpenFillet: an AI copilot in a chat panel (workbench "OpenFillet", also under Tools)
that models, edits and inspects geometry through tool calls to a language model the user chooses
(Anthropic, OpenAI, Gemini, OpenAI-compatible services, or local models through Ollama / LM Studio).
Standard library only: no Python dependencies, nothing vendored. Legacy InitGui layout; the add-on
does not change sys.path (only the separate command-line tools do, outside FreeCAD's GUI). License MIT
(package.xml and LICENSE agree).

AI rules:
- Nothing is sent to a remote model service before the user allows that service in a dialog inside
  FreeCAD that names the service and every kind of data sent; per service, asked again when the
  service or the data change, revocable under Settings > Privacy. Enforced in the provider layer for
  every request, including "Fetch models". Local endpoints (localhost) need no consent.
- No remote service is selected by default (default: Ollama, local). API keys in environment
  variables are read only after consent.
- API keys are kept in the macOS Keychain, Windows Credential Manager or the Secret Service;
  the owner-only settings file is only a fallback, and Settings says when it is used.
- run_python shows the code and runs only after approval, one undo transaction per change;
  automatic approval is an opt-in setting, off by default.
- The optional MCP listener binds to 127.0.0.1, starts only when enabled, and requires a token.
Details: docs/addon-index.md in the repository.
```

If the maintainers add it to `Data/Index.json`, the entry follows the Addon Catalog schema; for the
`main` branch it would look like this (with a release branch, use its name in `git_ref` and the zip URL):

```json
"OpenFillet": [
  {
    "repository": "https://github.com/Amir-Parsian/openfillet",
    "git_ref": "main",
    "branch_display_name": "main",
    "zip_url": "https://github.com/Amir-Parsian/openfillet/archive/refs/heads/main.zip"
  }
]
```

## Before submitting: checklist for the owner

1. Wait until 30 December 2026 (repository age).
2. Decide on the file-tool approval in the add-on and the auto-approve and MCP warnings (table above).
3. Release 1.0.0 (version and date in `package.xml`, `pyproject.toml`, `openfillet/__init__.py`) and
   tag it. (The README's *What works and what doesn't yet* section, which the Qualities ask for, is
   there.)
4. Try the consent dialog and key storage once on real macOS and Windows (only Linux was run for real).
5. Gather user testing feedback; add the `freecad` and `addon` topics to the repository.
6. Open the *Addon - Addition* issue with the text above.
