# Setup Doctor

**Find out why a freshly cloned repo won't start.** A read-only preflight for Python and Node projects, with plain-English fixes and JSON for automation. No accounts, network calls, installs, or API keys are needed to run the bundled CLI.

![Setup Doctor demo: wrong runtime, missing required environment key, and busy port become three passing checks](docs/demo.svg)

## Run the demo

Requires **Python 3.11+**. The demo reproduces those three failures in a temporary directory, fixes the fixture, and reruns the checks. It does not touch an existing repo.

~~~sh
git clone https://github.com/ByteBuilder1811/setup-doctor.git
cd setup-doctor
python3 examples/demo.py
~~~

## Check a real repo

~~~sh
python3 -B -m setup_doctor /path/to/repo
~~~

**Real run on macOS:** Setup Doctor checked [DocuDiff](https://github.com/ByteBuilder1811/dicudiff) with its two documented dev ports.

~~~sh
python3 -B -m setup_doctor /path/to/docudiff --port 8000 --port 5173
~~~

~~~text
[INFO] 16 example-only environment key(s) not set; not treated as blockers.
[PASS] TCP 5173 was bindable on 127.0.0.1 at check time.
[PASS] TCP 8000 was bindable on 127.0.0.1 at check time.

2 passed  |  0 warning(s)  |  0 blocker(s)
~~~

This checks local port availability. It does not start DocuDiff or verify its dependencies. The real repo test also caught a design mistake in the first implementation: treating every example key as mandatory. The current tool only blocks on keys explicitly listed as required, and a regression test checks that behaviour.

To get a single portable CLI, build and run the archive:

~~~sh
python3 scripts/build_zipapp.py
python3 dist/setup-doctor.pyz /path/to/repo --json
~~~

Optional installation from a clone: **pip install .** in a virtual environment, then run **setup-doctor /path/to/repo**. Standard Python build tooling is only required for installation, not for the archive or module entry point.

## What it checks

| Check | How it works | What it deliberately does not do |
| --- | --- | --- |
| Runtime versions | Compares Python used to launch the CLI with **.python-version** and **pyproject.toml**; compares Node on PATH with **.nvmrc** and **package.json**. | Does not inspect every interpreter installed on your computer, nor interpret every npm or PEP 440 expression. Unsupported rules produce a warning. |
| Package manager | Looks at **packageManager** and npm, pnpm, Yarn and Bun lockfiles. Warns about conflicting locks and checks that the selected manager is on PATH. | Does not install dependencies or run a package manager. |
| Environment keys | Checks **env.required** in **.setup-doctor.toml** against **.env**, **.env.local**, and the inherited environment. Keys found only in an example file are informational, not required. | Does not evaluate, report, or validate values. It checks presence, not whether credentials are correct. |
| Local TCP ports | Briefly attempts to bind an IPv4 loopback port and releases it immediately. | No remote targets, no process termination, and no claim about IPv6 or whether the port remains free. |

Ports are selected in this order: explicit **--port** flags, a **ports** list in **.setup-doctor.toml**, then literal **--port** options from the dev/start/serve/preview entries in **package.json**. Without a declared port, the check is skipped rather than guessing a framework default. Use a configuration file for Python apps or for ports set by variables.

~~~toml
# .setup-doctor.toml
ports = [3000, 8000]

[env]
required = ["DATABASE_URL"]  # key names only, never put values here
~~~

The **env.required** list is optional. Use it only when the project really requires a key. An example file often mixes defaults and optional features; its presence alone never causes a missing-key failure.

Run against the specific app directory in a monorepo. Setup Doctor intentionally inspects only the supplied directory, skipping symlinks and oversized inputs. It does not execute repository scripts or source dotenv files. The only runtime subprocess is Node's version command, found outside the inspected repository, with a reduced environment. The built-in checks only predict common setup blockers; passing them does not promise the application itself will start.

### Automation

**--json** returns a schema version, severity counts, the exit code and findings with an ID, status, message and optional next step.

- **0**: no blockers.
- **1**: a blocker, or any warning with **--strict**.
- **2**: invalid command arguments or project path.

### Verify and build

~~~sh
python3 -B -m unittest discover -s tests -v
python3 scripts/build_zipapp.py
~~~

The CI workflow is set up for Linux, macOS and Windows. The local demo exercises actual loopback port contention and release, and the tests cover version matching, dotenv key privacy, invalid input, and CLI status codes.

**One engineering decision:** A failed lookup must not be mistaken for a negative result. An unsupported version expression produces a warning, an unreadable dotenv file can leave keys unverified, and a denied local bind is not reported as an occupied port.
